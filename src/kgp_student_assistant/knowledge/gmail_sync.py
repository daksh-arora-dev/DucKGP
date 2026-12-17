"""Resumable, opt-in Gmail backfill and incremental sync operations."""

import asyncio
import base64
import hashlib
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.integrations.gmail import admin_db, gmail_access_token
from kgp_student_assistant.knowledge.documents import chunk_by_section
from kgp_student_assistant.knowledge.embedding_client import EmbeddingClient, embedding_model_id

logger = logging.getLogger(__name__)
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"


class GmailApiError(RuntimeError):
    """Sanitized Gmail API failure that does not retain message content."""

    def __init__(self, status_code: int, *, retryable: bool = False):
        self.status_code = status_code
        self.retryable = retryable
        super().__init__(f"Gmail API returned HTTP {status_code}.")


class GmailIndexingPaused(RuntimeError):
    """Raised at a checkpoint when the user pauses indexing."""


class _HtmlText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text: list[str] = []
        self.hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "head"}:
            self.hidden += 1
        elif not self.hidden and tag in {"p", "br", "div", "li", "tr"}:
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "head"} and self.hidden:
            self.hidden -= 1
        elif not self.hidden and tag in {"p", "div", "li", "tr"}:
            self.text.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.text.append(data)


def _decode_part(data: str | None) -> str:
    if not data:
        return ""
    try:
        raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        return raw.decode("utf-8", errors="replace")
    except (ValueError, base64.binascii.Error):
        return ""


def _find_mime_part(payload: dict[str, Any], mime_type: str) -> str:
    if payload.get("mimeType", "").lower() == mime_type:
        content = _decode_part(payload.get("body", {}).get("data"))
        if content:
            return content
    for part in payload.get("parts", []):
        if content := _find_mime_part(part, mime_type):
            return content
    return ""


def clean_email_body(payload: dict[str, Any]) -> str:
    """Prefer plain text, fall back to HTML text, then remove quoted history/signatures."""
    body = _find_mime_part(payload, "text/plain")
    if not body:
        html = _find_mime_part(payload, "text/html")
        parser = _HtmlText()
        parser.feed(html)
        body = "".join(parser.text)
    lines = [" ".join(line.split()) for line in body.replace("\r", "").splitlines()]
    cleaned: list[str] = []
    for line in lines:
        if re.match(r"^\s*--\s*$", line):
            break
        if re.match(r"^\s*>+", line):
            break
        if re.match(r"^On .{1,200}wrote:\s*$", line, re.IGNORECASE):
            break
        if re.match(r"^-{2,}\s*Original Message\s*-{2,}$", line, re.IGNORECASE):
            break
        cleaned.append(line)
    return "\n".join(line for line in cleaned if line).strip()


def _message_date(message: dict[str, Any], headers: dict[str, str]) -> str | None:
    internal_date = message.get("internalDate")
    if internal_date:
        try:
            return datetime.fromtimestamp(int(internal_date) / 1000, UTC).isoformat()
        except (ValueError, OSError, OverflowError):
            pass
    try:
        parsed = parsedate_to_datetime(headers["date"])
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def email_chunk_rows(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract useful, deduplicated-sized chunks and source metadata from one email."""
    payload = message.get("payload", {})
    headers = {
        str(header.get("name", "")).lower(): str(header.get("value", ""))
        for header in payload.get("headers", [])
    }
    body = clean_email_body(payload)
    if not body:
        return []
    subject = headers.get("subject", "")
    sender = headers.get("from", "")
    recipients = [address for _, address in getaddresses([
        headers.get("to", ""), headers.get("cc", ""), headers.get("bcc", "")
    ]) if address]
    chunks = chunk_by_section(
        body,
        target_tokens=settings.rag_chunk_tokens,
        overlap_tokens=settings.rag_chunk_overlap_tokens,
    )
    rows = []
    for chunk_index, (_section, content) in enumerate(chunks):
        digest = hashlib.sha256(f"{subject}\n{sender}\n{content}".encode()).hexdigest()
        rows.append({
            "message_id": str(message.get("id", "")),
            "thread_id": str(message.get("threadId", "")),
            "chunk_index": chunk_index,
            "subject": subject,
            "sender": sender,
            "recipients": recipients,
            "sent_at": _message_date(message, headers),
            "labels": list(message.get("labelIds", [])),
            "content": content,
            "content_hash": digest,
        })
    return rows


async def gmail_api_get(
    client: httpx.AsyncClient,
    access_token: str,
    resource: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Call Gmail's read API with retries for quota and server errors."""
    for attempt in range(settings.gmail_api_max_retries + 1):
        try:
            response = await client.get(
                f"{GMAIL_API}/{resource}",
                headers={"Authorization": f"Bearer {access_token}"},
                params=params,
            )
        except httpx.RequestError as exc:
            if attempt >= settings.gmail_api_max_retries:
                raise GmailApiError(0, retryable=True) from exc
            delay_seconds = settings.gmail_api_retry_base_seconds * min(2**attempt, 60)
            logger.warning(
                "Gmail API connection failed; retrying",
                extra={
                    "attempt": attempt + 1,
                    "delay_seconds": delay_seconds,
                    "error_type": type(exc).__name__,
                },
            )
            await asyncio.sleep(delay_seconds)
            continue
        if response.status_code == 404:
            raise GmailApiError(404)
        retryable = response.status_code == 429 or response.status_code >= 500
        if response.status_code == 403:
            try:
                reasons = response.json().get("error", {}).get("errors", [])
                retryable = any(
                    item.get("reason") in {"rateLimitExceeded", "userRateLimitExceeded"}
                    for item in reasons
                )
            except (ValueError, AttributeError):
                retryable = False
        if response.is_success:
            try:
                return response.json()
            except ValueError as exc:
                raise GmailApiError(response.status_code) from exc
        if not retryable or attempt >= settings.gmail_api_max_retries:
            raise GmailApiError(response.status_code, retryable=retryable)
        try:
            retry_after = float(response.headers.get("Retry-After", "0"))
        except ValueError:
            retry_after = 0
        delay_seconds = max(
            retry_after,
            settings.gmail_api_retry_base_seconds * min(2**attempt, 60),
        )
        logger.warning(
            "Gmail API quota/server response; retrying",
            extra={
                "http_status": response.status_code,
                "attempt": attempt + 1,
                "delay_seconds": delay_seconds,
            },
        )
        await asyncio.sleep(delay_seconds)
    raise GmailApiError(0, retryable=True)


async def _get_sync_state(user_id: str) -> dict[str, Any] | None:
    rows = await admin_db(
        "GET", "gmail_sync_state",
        params={"user_id": f"eq.{user_id}", "select": "*"},
    )
    return rows[0] if rows else None


async def _patch_sync_state(user_id: str, values: dict[str, Any]) -> None:
    params = {"user_id": f"eq.{user_id}"}
    # A worker may finish an HTTP call just as the user pauses. Never let that
    # late checkpoint change the user's paused state back to backfilling.
    if values.get("status") in {"backfilling", "syncing", "indexed", "active"}:
        params["status"] = "not.in.(paused,disabled)"
    await admin_db(
        "PATCH", "gmail_sync_state",
        params=params,
        payload={**values, "updated_at": datetime.now(UTC).isoformat()},
    )


async def _patch_job(job_id: str, values: dict[str, Any]) -> None:
    await admin_db(
        "PATCH", "jobs",
        params={"id": f"eq.{job_id}"},
        payload={**values, "updated_at": datetime.now(UTC).isoformat()},
    )


async def _index_messages(
    client: httpx.AsyncClient,
    access_token: str,
    user_id: str,
    message_ids: list[str],
    scope_months: int | None = None,
) -> int:
    rows: list[dict[str, Any]] = []
    for message_id in dict.fromkeys(message_ids):
        try:
            message = await gmail_api_get(
                client, access_token, f"messages/{message_id}", {"format": "full"}
            )
        except GmailApiError as exc:
            if exc.status_code == 404:
                # The message may have been deleted after list/history returned it.
                continue
            raise
        message_rows = email_chunk_rows(message)
        if scope_months is not None and message_rows:
            sent_at = message_rows[0].get("sent_at")
            if sent_at:
                cutoff = datetime.now(UTC) - timedelta(days=scope_months * 30)
                if datetime.fromisoformat(sent_at) < cutoff:
                    continue
        rows.extend(message_rows)
    if not rows:
        return 0
    return int(await admin_db(
        "POST", "rpc/upsert_gmail_email_chunks",
        payload={"p_user_id": user_id, "p_items": rows},
    ))


async def _embed_pending_user_mail(user_id: str, job_id: str) -> int:
    """Embed pending chunks for this user, with explicit user id on every RPC."""
    saved = 0
    started = time.monotonic()
    for _ in range(1000):
        rows = await admin_db(
            "POST", "rpc/get_email_chunks_to_embed",
            payload={
                "p_user_id": user_id,
                "p_limit": settings.embedding_batch_size,
                "p_embedding_model": embedding_model_id(),
            },
        )
        if not rows:
            break
        texts = ["\n".join(part for part in (row["subject"], row["sender"], row["content"]) if part) for row in rows]

        def embed_batch(batch_texts: list[str] = texts) -> list[list[float]]:
            with httpx.Client(timeout=60) as sync_client:
                return EmbeddingClient(sync_client).embed_texts(
                    batch_texts, input_type="document"
                )

        vectors = await asyncio.to_thread(embed_batch)
        items = [
            {
                "chunk_id": row["chunk_id"],
                "content_hash": row["content_hash"],
                "embedding_model": embedding_model_id(),
                "embedding": vector,
            }
            for row, vector in zip(rows, vectors, strict=True)
        ]
        batch_saved = int(await admin_db(
            "POST", "rpc/save_email_chunk_embeddings",
            payload={"p_user_id": user_id, "p_items": items},
        ))
        saved += batch_saved
        logger.info(
            "Gmail embedding batch completed",
            extra={
                "batch_size": len(rows),
                "chunks_saved": batch_saved,
                "duration_seconds": round(time.monotonic() - started, 3),
            },
        )
        await _patch_job(job_id, {"locked_at": datetime.now(UTC).isoformat()})
    return saved


async def _gmail_profile(client: httpx.AsyncClient, access_token: str) -> dict[str, Any]:
    return await gmail_api_get(client, access_token, "profile")


async def _run_backfill(
    client: httpx.AsyncClient,
    access_token: str,
    job: dict[str, Any],
    state: dict[str, Any],
) -> None:
    user_id = str(job["user_id"])
    if state["status"] in {"active", "indexed"}:
        return
    if not state.get("history_id"):
        profile = await _gmail_profile(client, access_token)
        await _patch_sync_state(user_id, {
            "history_id": str(profile["historyId"]), "status": "backfilling"
        })
        state["history_id"] = str(profile["historyId"])
    else:
        await _patch_sync_state(user_id, {"status": "backfilling"})

    page_token = state.get("backfill_page_token")
    query = f"newer_than:{int(state['scope_months'])}m"
    while True:
        current = await _get_sync_state(user_id)
        if not current or current.get("status") in {"disabled", "paused"}:
            raise GmailIndexingPaused()
        if current.get("status") in {"active", "indexed"}:
            return
        params: dict[str, Any] = {
            "q": query,
            "maxResults": settings.gmail_sync_batch_size,
        }
        if page_token:
            params["pageToken"] = page_token
        page = await gmail_api_get(client, access_token, "messages", params)
        ids = [str(item["id"]) for item in page.get("messages", []) if item.get("id")]
        await _index_messages(
            client, access_token, user_id, ids, scope_months=int(state["scope_months"])
        )
        await _embed_pending_user_mail(user_id, str(job["id"]))
        current = await _get_sync_state(user_id)
        if not current or current.get("status") in {"disabled", "paused"}:
            raise GmailIndexingPaused()
        page_token = page.get("nextPageToken")
        await _patch_sync_state(user_id, {
            "backfill_page_token": page_token,
            "status": "backfilling",
            "last_error": None,
        })
        await _patch_job(job["id"], {"locked_at": datetime.now(UTC).isoformat()})
        if not page_token:
            await _patch_sync_state(user_id, {
                "backfill_page_token": None,
                "status": "indexed",
                "last_synced_at": datetime.now(UTC).isoformat(),
                "last_error": None,
            })
            return


async def _delete_message_chunks(user_id: str, message_ids: list[str]) -> None:
    for message_id in dict.fromkeys(message_ids):
        await admin_db(
            "DELETE", "email_chunks",
            params={"user_id": f"eq.{user_id}", "message_id": f"eq.{message_id}"},
        )


async def _delete_all_user_chunks(user_id: str) -> None:
    await admin_db("DELETE", "email_chunks", params={"user_id": f"eq.{user_id}"})


async def _run_incremental(
    client: httpx.AsyncClient,
    access_token: str,
    job: dict[str, Any],
    state: dict[str, Any],
) -> None:
    user_id = str(job["user_id"])
    payload = job.get("payload", {})
    start_history_id = str(payload.get("history_start_id") or state.get("history_id") or "")
    if not start_history_id:
        raise GmailApiError(404)
    page_token = payload.get("history_page_token")
    await _patch_sync_state(user_id, {"status": "syncing"})
    latest_history_id = start_history_id
    while True:
        if not await _get_sync_state(user_id):
            return
        params: dict[str, Any] = {
            "startHistoryId": start_history_id,
            "historyTypes": ["messageAdded", "messageDeleted"],
        }
        if page_token:
            params["pageToken"] = page_token
        page = await gmail_api_get(client, access_token, "history", params)
        added: list[str] = []
        deleted: list[str] = []
        for change in page.get("history", []):
            added.extend(
                str(event["message"]["id"])
                for event in change.get("messagesAdded", [])
                if event.get("message", {}).get("id")
            )
            deleted.extend(
                str(event["message"]["id"])
                for event in change.get("messagesDeleted", [])
                if event.get("message", {}).get("id")
            )
        await _index_messages(
            client, access_token, user_id, added, scope_months=int(state["scope_months"])
        )
        await _delete_message_chunks(user_id, deleted)
        await _embed_pending_user_mail(user_id, str(job["id"]))
        latest_history_id = str(page.get("historyId") or latest_history_id)
        page_token = page.get("nextPageToken")
        await _patch_job(job["id"], {
            "locked_at": datetime.now(UTC).isoformat(),
            "payload": {
                "mode": "incremental",
                "history_start_id": start_history_id,
                "history_page_token": page_token,
            },
        })
        if not page_token:
            break
    await _patch_sync_state(user_id, {
        "history_id": latest_history_id,
        "status": "indexed",
        "last_synced_at": datetime.now(UTC).isoformat(),
        "last_error": None,
    })


async def process_gmail_job(client: httpx.AsyncClient, job: dict[str, Any]) -> None:
    """Run one full or incremental sync, persisting checkpoints as each page succeeds."""
    user_id = str(job["user_id"])
    job_id = str(job["id"])
    started = time.monotonic()
    state = await _get_sync_state(user_id)
    if not state or state.get("status") in {"disabled", "paused"}:
        await _patch_job(job_id, {"status": "cancelled", "finished_at": datetime.now(UTC).isoformat(), "locked_at": None})
        return
    try:
        mode = job.get("payload", {}).get("mode", "backfill")
        if mode == "embed_only":
            await _embed_pending_user_mail(user_id, job_id)
        elif mode == "incremental":
            # Older deployments may have left a queued incremental job behind.
            # Complete it without fetching new mail; Gmail updates are manual.
            await _patch_sync_state(user_id, {
                "status": "indexed",
                "last_error": None,
            })
        else:
            access_token = await gmail_access_token(user_id)
            await _run_backfill(client, access_token, job, state)
        await _patch_job(job_id, {
            "status": "succeeded",
            "finished_at": datetime.now(UTC).isoformat(),
            "locked_at": None,
            "last_error": None,
        })
        logger.info(
            "Gmail indexing job completed; automatic future sync is disabled",
            extra={"job_id": job_id, "duration_seconds": round(time.monotonic() - started, 3)},
        )
    except GmailIndexingPaused:
        await _patch_job(job_id, {
            "status": "cancelled",
            "finished_at": datetime.now(UTC).isoformat(),
            "locked_at": None,
            "last_error": None,
        })
        logger.info("Gmail indexing paused at a saved checkpoint", extra={"job_id": job_id})
    except Exception as exc:  # noqa: BLE001 - a job must be rescheduled on any operational error.
        attempt = int(job.get("attempts", 1))
        max_attempts = int(job.get("max_attempts", 8))
        terminal = attempt >= max_attempts
        delay_seconds = min(30 * (2 ** max(attempt - 1, 0)), 3600)
        safe_error = (
            f"Gmail API HTTP {exc.status_code}"
            if isinstance(exc, GmailApiError)
            else f"Sync error: {type(exc).__name__}"
        )
        await _patch_job(job_id, {
            "status": "failed" if terminal else "queued",
            "run_after": datetime.fromtimestamp(datetime.now(UTC).timestamp() + delay_seconds, UTC).isoformat(),
            "locked_at": None,
            "finished_at": datetime.now(UTC).isoformat() if terminal else None,
            "last_error": safe_error,
        })
        await _patch_sync_state(user_id, {
            "status": "failed" if terminal else state.get("status", "backfilling"),
            "last_error": safe_error,
        })
        logger.warning(
            "Gmail sync job failed",
            extra={
                "job_id": job_id,
                "attempt": attempt,
                "retrying": not terminal,
                "error_type": type(exc).__name__,
                "duration_seconds": round(time.monotonic() - started, 3),
            },
        )
