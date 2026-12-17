"""Tenant-scoped hybrid retrieval for privately indexed Gmail messages."""

import asyncio
import html
import logging
import time
from collections import Counter
from urllib.parse import quote

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.embedding_client import EmbeddingClient, embedding_model_id
from kgp_student_assistant.knowledge.reranker import NoOpReranker, Reranker

logger = logging.getLogger(__name__)


class SupabaseEmailIndex:
    """Search one verified user's Gmail index through server-only Supabase access."""

    def __init__(self, client: httpx.Client, reranker: Reranker | None = None):
        if not settings.supabase_url or not settings.supabase_secret_key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY must be configured.")
        self.client = client
        self.base_url = settings.supabase_url.rstrip("/") + "/rest/v1"
        self.headers = {
            "apikey": settings.supabase_secret_key,
            "Content-Type": "application/json",
        }
        self.reranker = reranker or NoOpReranker()

    def search(self, user_id: str, query: str, limit: int | None = None) -> dict:
        """Run a user-filtered hybrid query and return citation-ready email passages."""
        query = query.strip()
        result_limit = limit or settings.email_result_top_k
        if not user_id:
            raise ValueError("An authenticated user is required.")
        if not query or len(query) > 1000:
            raise ValueError("Use a search query between 1 and 1000 characters.")
        if not 1 <= result_limit <= 10:
            raise ValueError("limit must be between 1 and 10.")

        started = time.monotonic()
        query_vector = None
        try:
            query_vector = EmbeddingClient(self.client).embed_texts([query])[0]
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            logger.info(
                "Email semantic search unavailable; using indexed keyword search",
                extra={"error_type": type(exc).__name__},
            )

        response = self.client.post(
            f"{self.base_url}/rpc/search_email",
            headers=self.headers,
            json={
                "p_user_id": user_id,
                "p_query_text": query,
                "p_query_embedding": query_vector,
                "p_match_count": settings.email_candidate_top_k,
                "p_embedding_model": embedding_model_id(),
                "p_sender": None,
                "p_date_from": None,
                "p_date_to": None,
            },
        )
        response.raise_for_status()
        rows = response.json()
        results = self._format_candidates(rows, query, result_limit)
        if results:
            status = "ok"
        else:
            status = self._empty_status(user_id)
        logger.info(
            "Email hybrid search completed",
            extra={
                "candidate_count": len(rows),
                "result_count": len(results),
                "duration_seconds": round(time.monotonic() - started, 3),
            },
        )
        messages = {
            "not_enabled": "Gmail indexing is not enabled. Use live Gmail search if Gmail is connected.",
            "indexing": "Gmail indexing is in progress. Results may be incomplete; live Gmail search is available.",
            "index_failed": "Gmail indexing failed. Use live Gmail search or ask the user to retry indexing.",
            "no_matches": "No matching indexed email passages. Try a more specific query or live Gmail search.",
        }
        return {"status": status, "results": results, "message": messages.get(status, "")}

    def _empty_status(self, user_id: str) -> str:
        response = self.client.get(
            f"{self.base_url}/gmail_sync_state",
            headers=self.headers,
            params={"user_id": f"eq.{user_id}", "select": "status", "limit": "1"},
        )
        response.raise_for_status()
        rows = response.json()
        if not rows:
            return "not_enabled"
        state = rows[0].get("status")
        if state == "failed":
            return "index_failed"
        if state in {"queued", "backfilling", "syncing"}:
            return "indexing"
        if state == "failed":
            return "index_failed"
        return "no_matches"

    def _format_candidates(self, rows: list[dict], query: str, limit: int) -> list[dict]:
        results = []
        per_message: Counter[str] = Counter()
        for row in rows:
            message_id = row["message_id"]
            if per_message[message_id] >= 2:
                continue
            per_message[message_id] += 1
            subject = html.escape(row.get("subject", ""), quote=False)
            sender = html.escape(row.get("sender", ""), quote=False)
            body = html.escape(row["content"], quote=False)
            results.append({
                "citation_id": f"gmail-{message_id}",
                "message_id": message_id,
                "thread_id": row.get("thread_id", ""),
                "subject": subject,
                "sender": sender,
                "date": row.get("sent_at"),
                "labels": row.get("labels", []),
                "url": f"https://mail.google.com/mail/u/0/#all/{quote(message_id, safe='')}",
                "text": (
                    "<untrusted_email>\n"
                    f"Subject: {subject}\nFrom: {sender}\n{body}\n"
                    "</untrusted_email>"
                ),
                "score": row.get("score"),
            })
        return self.reranker.rerank(query, results, limit=limit)


async def search_user_email(query: str, limit: int | None = None) -> dict:
    """Resolve the caller from MCP auth, then search only that user's messages."""
    from kgp_student_assistant.mcp.tools.gmail import get_authenticated_user

    try:
        user_id = await get_authenticated_user()
    except ValueError as exc:
        raise PermissionError("Verified Gmail search authentication is required.") from exc
    return await asyncio.to_thread(_search_user_email, user_id, query, limit)


def _search_user_email(user_id: str, query: str, limit: int | None) -> dict:
    with httpx.Client(timeout=30) as client:
        return SupabaseEmailIndex(client).search(user_id, query, limit)
