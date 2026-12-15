"""Small reranking interface; the default preserves the database's RRF order."""

from typing import Any, Protocol


class Reranker(Protocol):
    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        """Return the best candidates for the query, up to ``limit`` results."""


class NoOpReranker:
    """Default reranker: keep the hybrid search order and trim to top-k."""

    def rerank(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        *,
        limit: int,
    ) -> list[dict[str, Any]]:
        del query
        if limit < 0:
            raise ValueError("limit cannot be negative")
        return candidates[:limit]
