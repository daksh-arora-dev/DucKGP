"""Embed pending website and opted-in Gmail chunks with Gemini.

Run from the repository root:
    python -m kgp_student_assistant.knowledge.auto_embedder
"""

import argparse
import json

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.embedding_client import (
    EmbeddingClient,
    embedding_model_id,
)
from kgp_student_assistant.knowledge.embedding_worker import PendingChunk


def _admin_request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    payload: dict | None = None,
    headers: dict | None = None,
) -> httpx.Response:
    if not settings.supabase_url or not settings.supabase_secret_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY must be configured.")
    request_headers = {
        "apikey": settings.supabase_secret_key,
        "Authorization": f"Bearer {settings.supabase_secret_key}",
        "Content-Type": "application/json",
    }
    if headers:
        request_headers.update(headers)
    response = client.request(
        method,
        f"{settings.supabase_url.rstrip('/')}/rest/v1/{path.lstrip('/')}",
        headers=request_headers,
        params=params,
        json=payload,
    )
    response.raise_for_status()
    return response


def _all_rows(client: httpx.Client, table: str, select: str) -> list[dict]:
    """Read a service table in pages so large accounts are not truncated."""
    rows: list[dict] = []
    page_size = 1000
    start = 0
    while True:
        response = _admin_request(
            client,
            "GET",
            table,
            params={"select": select, "limit": page_size},
            headers={"Range": f"{start}-{start + page_size - 1}"},
        )
        page = response.json()
        if not isinstance(page, list):
            raise RuntimeError(f"Supabase returned an invalid response for {table}.")
        rows.extend(page)
        if len(page) < page_size:
            return rows
        start += page_size


def _embed_website_chunks(
    client: httpx.Client,
    embedder: EmbeddingClient,
    *,
    batch_size: int,
    max_batches: int,
) -> dict[str, int | bool]:
    seen = saved = batches = 0
    for _ in range(max_batches):
        response = _admin_request(
            client,
            "POST",
            "rpc/get_knowledge_chunks_to_embed",
            payload={
                "p_limit": batch_size,
                "p_embedding_model": embedding_model_id(),
            },
        )
        response.raise_for_status()
        rows = response.json()
        if not rows:
            return {
                "chunks_seen": seen,
                "chunks_saved": saved,
                "batches": batches,
                "limit_reached": False,
            }

        chunks = [PendingChunk(**row) for row in rows]
        texts = [
            "\n".join(part for part in (item.title, item.section, item.content) if part)
            for item in chunks
        ]
        vectors = embedder.embed_texts(texts, input_type="document")
        items = [
            {
                "chunk_id": chunk.chunk_id,
                "content_hash": chunk.content_hash,
                "embedding_model": embedding_model_id(),
                "embedding": vector,
            }
            for chunk, vector in zip(chunks, vectors, strict=True)
        ]
        save_response = _admin_request(
            client,
            "POST",
            "rpc/save_knowledge_chunk_embeddings",
            payload={"p_items": items},
        )
        save_response.raise_for_status()
        batch_saved = int(save_response.json())
        seen += len(chunks)
        saved += batch_saved
        batches += 1
        print(f"Website embeddings: batch {batches}, saved {batch_saved} chunks")
        if batch_saved == 0:
            break

    remaining = _admin_request(
        client,
        "POST",
        "rpc/get_knowledge_chunks_to_embed",
        payload={
            "p_limit": 1,
            "p_embedding_model": embedding_model_id(),
        },
    ).json()
    return {
        "chunks_seen": seen,
        "chunks_saved": saved,
        "batches": batches,
        "limit_reached": bool(remaining),
    }


def _embed_one_users_email(
    client: httpx.Client,
    embedder: EmbeddingClient,
    user_id: str,
    *,
    batch_size: int,
    max_batches: int,
) -> dict[str, int | bool]:
    seen = saved = batches = 0
    for _ in range(max_batches):
        response = _admin_request(
            client,
            "POST",
            "rpc/get_email_chunks_to_embed",
            payload={
                "p_user_id": user_id,
                "p_limit": batch_size,
                "p_embedding_model": embedding_model_id(),
            },
        )
        rows = response.json()
        if not rows:
            return {
                "chunks_seen": seen,
                "chunks_saved": saved,
                "batches": batches,
                "limit_reached": False,
            }

        texts = [
            "\n".join(part for part in (row["subject"], row["sender"], row["content"]) if part)
            for row in rows
        ]
        vectors = embedder.embed_texts(texts, input_type="document")
        items = [
            {
                "chunk_id": row["chunk_id"],
                "content_hash": row["content_hash"],
                "embedding_model": embedding_model_id(),
                "embedding": vector,
            }
            for row, vector in zip(rows, vectors, strict=True)
        ]
        save_response = _admin_request(
            client,
            "POST",
            "rpc/save_email_chunk_embeddings",
            payload={"p_user_id": user_id, "p_items": items},
        )
        batch_saved = int(save_response.json())
        seen += len(rows)
        saved += batch_saved
        batches += 1
        print(f"Gmail embeddings: user batch {batches}, saved {batch_saved} chunks")
        if batch_saved == 0:
            break

    remaining = _admin_request(
        client,
        "POST",
        "rpc/get_email_chunks_to_embed",
        payload={
            "p_user_id": user_id,
            "p_limit": 1,
            "p_embedding_model": embedding_model_id(),
        },
    ).json()
    return {
        "chunks_seen": seen,
        "chunks_saved": saved,
        "batches": batches,
        "limit_reached": bool(remaining),
    }


def run(*, batch_size: int, max_batches: int) -> dict:
    if batch_size < 1 or batch_size > 500:
        raise ValueError("--batch-size must be between 1 and 500.")
    if max_batches < 1:
        raise ValueError("--max-batches must be at least 1.")

    with httpx.Client(timeout=90) as client:
        embedder = EmbeddingClient(client)
        website_report = _embed_website_chunks(
            client,
            embedder,
            batch_size=batch_size,
            max_batches=max_batches,
        )

        states = _all_rows(client, "gmail_sync_state", "user_id,status")
        active_states = [
            row for row in states if row.get("status") in {"indexed", "active"}
        ]
        # Do not race a Gmail backfill that is already fetching or embedding.
        jobs_response = _admin_request(
            client,
            "GET",
            "jobs",
            params={
                "select": "user_id",
                "job_type": "eq.gmail_sync",
                "status": "eq.running",
            },
        )
        running_users = {str(row["user_id"]) for row in jobs_response.json()}
        active_user_ids = {
            str(row["user_id"])
            for row in active_states
        }
        skipped_running = active_user_ids & running_users
        eligible = sorted(active_user_ids - running_users)

        gmail_totals = {"chunks_seen": 0, "chunks_saved": 0, "batches": 0}
        gmail_limit_reached = False
        for number, user_id in enumerate(eligible, start=1):
            print(f"Checking Gmail embeddings for eligible account {number}/{len(eligible)}")
            user_report = _embed_one_users_email(
                client,
                embedder,
                user_id,
                batch_size=batch_size,
                max_batches=max_batches,
            )
            for key in gmail_totals:
                gmail_totals[key] += int(user_report[key])
            gmail_limit_reached = gmail_limit_reached or bool(user_report["limit_reached"])

        return {
            "embedding_provider": settings.embedding_provider,
            "embedding_model": embedding_model_id(),
            "website": website_report,
            "gmail": {
                **gmail_totals,
                "eligible_users": len(eligible),
                "users_skipped_by_status": len(states) - len(active_states),
                "users_with_running_gmail_jobs_skipped": len(skipped_running),
                "limit_reached": gmail_limit_reached,
            },
        }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Embed pending website and opted-in Gmail chunks using Gemini."
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=settings.embedding_batch_size,
        help="Chunks sent to Gemini at a time (1-500).",
    )
    parser.add_argument(
        "--max-batches",
        type=int,
        default=1000,
        help="Maximum batches per corpus or Gmail account as a safety limit.",
    )
    args = parser.parse_args()
    try:
        report = run(batch_size=args.batch_size, max_batches=args.max_batches)
    except (ValueError, RuntimeError, httpx.HTTPError, OSError) as exc:
        parser.exit(1, f"Auto-embedding failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
