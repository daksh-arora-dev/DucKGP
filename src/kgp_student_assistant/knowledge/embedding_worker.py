"""Batch worker for embeddings on the shared public website corpus."""

import logging
import time
from dataclasses import dataclass

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.embedding_client import EmbeddingClient, embedding_model_id

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingChunk:
    chunk_id: str
    content_hash: str
    title: str
    section: str
    content: str


def _rpc(client: httpx.Client, function: str, payload: dict) -> httpx.Response:
    if not settings.supabase_url or not settings.supabase_secret_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY must be configured.")
    return client.post(
        f"{settings.supabase_url.rstrip('/')}/rest/v1/rpc/{function}",
        headers={
            "apikey": settings.supabase_secret_key,
            "Content-Type": "application/json",
        },
        json=payload,
    )


def get_pending_chunks(client: httpx.Client, limit: int | None = None) -> list[PendingChunk]:
    """Fetch chunks that are missing an embedding or use stale content/model."""
    response = _rpc(
        client,
        "get_knowledge_chunks_to_embed",
        {
            "p_limit": limit or settings.embedding_batch_size,
            "p_embedding_model": embedding_model_id(),
        },
    )
    response.raise_for_status()
    return [PendingChunk(**row) for row in response.json()]


def embed_batch(
    client: httpx.Client,
    chunks: list[PendingChunk],
    embedder: EmbeddingClient | None = None,
) -> int:
    """Embed one batch and save only rows whose source hash is still current."""
    if not chunks:
        return 0
    model = embedder or EmbeddingClient(client)
    texts = ["\n".join(part for part in (chunk.title, chunk.section, chunk.content) if part) for chunk in chunks]
    vectors = model.embed_texts(texts, input_type="document")
    items = [
        {
            "chunk_id": chunk.chunk_id,
            "content_hash": chunk.content_hash,
            "embedding_model": embedding_model_id(),
            "embedding": vector,
        }
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]
    response = _rpc(client, "save_knowledge_chunk_embeddings", {"p_items": items})
    response.raise_for_status()
    return int(response.json())


def process_pending_embeddings(
    client: httpx.Client,
    *,
    max_batches: int = 20,
    embedder: EmbeddingClient | None = None,
) -> dict[str, int]:
    """Process bounded batches and report counts without exposing text or vectors."""
    if max_batches < 1:
        raise ValueError("max_batches must be at least one.")
    seen = 0
    saved = 0
    batches = 0
    started = time.monotonic()
    for _ in range(max_batches):
        chunks = get_pending_chunks(client)
        if not chunks:
            break
        saved += embed_batch(client, chunks, embedder)
        seen += len(chunks)
        batches += 1
    logger.info(
        "Website embedding batches completed",
        extra={
            "batches": batches,
            "batch_size": settings.embedding_batch_size,
            "chunks_seen": seen,
            "chunks_saved": saved,
            "duration_seconds": round(time.monotonic() - started, 3),
        },
    )
    return {"batches": batches, "chunks_seen": seen, "chunks_saved": saved}


def try_process_pending_embeddings(
    client: httpx.Client,
    *,
    max_batches: int = 20,
) -> dict[str, int | str]:
    """Best-effort crawl hook; failed embedding leaves text searchable by FTS."""
    try:
        return process_pending_embeddings(client, max_batches=max_batches)
    except (ValueError, RuntimeError, httpx.HTTPError, OSError) as exc:
        logger.warning(
            "Website chunks remain pending embedding",
            extra={"error_type": type(exc).__name__},
        )
        return {"batches": 0, "chunks_seen": 0, "chunks_saved": 0, "status": "pending"}
