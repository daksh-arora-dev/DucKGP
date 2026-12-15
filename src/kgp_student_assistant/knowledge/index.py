"""Website passage indexing: legacy SQLite plus the shared Supabase index."""

import hashlib
import logging
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.documents import Document, chunk_by_section, chunk_text
from kgp_student_assistant.knowledge.embedding_client import EmbeddingClient, embedding_model_id
from kgp_student_assistant.knowledge.reranker import NoOpReranker, Reranker

logger = logging.getLogger(__name__)

STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "of",
        "on",
        "or",
        "please",
        "tell",
        "than",
        "that",
        "the",
        "their",
        "there",
        "these",
        "this",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "iit",
        "kgp",
        "kharagpur",
    ]
)


class WebsiteIndex:
    """Legacy local SQLite index retained for existing scripts and tests."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def update(self, documents: list[Document]) -> int:
        """Replace successfully fetched sources in one transaction; retain other sources."""
        rows = [
            (doc.title, chunk, doc.url, doc.fetched_at, doc.page)
            for doc in documents
            for chunk in chunk_text(doc.text)
        ]
        if not rows:
            raise ValueError("No readable content found; the existing index was left unchanged.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
            connection.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
                "title, text, url UNINDEXED, fetched_at UNINDEXED, page UNINDEXED, "
                "tokenize='porter unicode61')"
            )
            # Empty extractions must not erase an earlier, readable version of a source.
            for url in {row[2] for row in rows}:
                connection.execute("DELETE FROM chunks WHERE url = ?", (url,))
            connection.executemany(
                "INSERT INTO chunks(title, text, url, fetched_at, page) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def search(self, query: str, limit: int = 5) -> dict:
        query = query.strip()
        if not query or len(query) > 1000:
            raise ValueError("Use a search query between 1 and 1000 characters.")
        if not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10.")
        if not self.path.is_file():
            return {"status": "not_indexed", "results": []}
        terms = list(
            dict.fromkeys(
                word
                for word in re.findall(r"[^\W_]+", query.casefold())
                if len(word) > 1 and word not in STOP_WORDS
            )
        )[:32]
        if not terms:
            return {"status": "no_matches", "results": []}
        # Quoted tokens keep user input out of the FTS query language.
        expression = " OR ".join(f'"{term}"' for term in terms)
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
            connection.row_factory = sqlite3.Row
            rows = connection.execute(
                "SELECT rowid, title, text, url, fetched_at, page FROM chunks "
                "WHERE chunks MATCH ? ORDER BY bm25(chunks, 3.0, 1.0) LIMIT ?",
                (expression, limit * 10),
            ).fetchall()
        results = []
        per_source = Counter()
        for row in rows:
            if per_source[row["url"]] >= 2:
                continue
            per_source[row["url"]] += 1
            page = int(row["page"]) if row["page"] is not None else None
            results.append(
                {
                    "citation_id": f"iitkgp-{row['rowid']}",
                    "title": row["title"],
                    "url": row["url"] + (f"#page={page}" if page else ""),
                    "text": row["text"],
                    "fetched_at": row["fetched_at"],
                    "page": page,
                }
            )
            if len(results) == limit:
                break
        return {"status": "ok" if results else "no_matches", "results": results}


class SupabaseWebsiteIndex:
    """Shared Postgres full-text index accessed through Supabase PostgREST."""

    def __init__(self, client: httpx.Client, reranker: Reranker | None = None):
        if not settings.supabase_url or not settings.supabase_secret_key:
            raise RuntimeError(
                "SUPABASE_URL and SUPABASE_SECRET_KEY must be set to use website search."
            )
        self.client = client
        self.base_url = settings.supabase_url.rstrip("/") + "/rest/v1"
        self.headers = {
            "apikey": settings.supabase_secret_key,
            "Content-Type": "application/json",
        }
        self.reranker = reranker or NoOpReranker()

    def update(self, documents: list[Document]) -> int:
        """Replace chunks for each successfully extracted source."""
        grouped: dict[str, list[dict]] = {}
        for document in documents:
            for section, chunk in chunk_by_section(
                document.text,
                target_tokens=settings.rag_chunk_tokens,
                overlap_tokens=settings.rag_chunk_overlap_tokens,
            ):
                grouped.setdefault(document.url, []).append(
                    {
                        "title": document.title,
                        "section": section,
                        "content": chunk,
                        "fetched_at": document.fetched_at,
                        "pdf_page": document.page,
                    }
                )
        if not grouped or not any(grouped.values()):
            raise ValueError("No readable content found; the existing index was left unchanged.")

        written = 0
        for source_url, chunks in grouped.items():
            if not chunks:
                continue
            payload_chunks = []
            for number, chunk in enumerate(chunks):
                digest = hashlib.sha256(
                    f"{chunk['section']}\n{chunk['content']}".encode()
                ).hexdigest()
                payload_chunks.append(
                    {
                        "chunk_number": number,
                        **chunk,
                        "content_hash": digest,
                    }
                )
            response = self.client.post(
                f"{self.base_url}/rpc/replace_knowledge_source_chunks",
                headers=self.headers,
                json={"p_source_url": source_url, "p_chunks": payload_chunks},
            )
            response.raise_for_status()
            written += int(response.json())
        return written

    def search(self, query: str, limit: int = 5) -> dict:
        query = query.strip()
        if not query or len(query) > 1000:
            raise ValueError("Use a search query between 1 and 1000 characters.")
        if not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10.")
        started = time.monotonic()
        try:
            vector = EmbeddingClient(self.client).embed_texts([query])[0]
            response = self.client.post(
                f"{self.base_url}/rpc/search_knowledge",
                headers=self.headers,
                json={
                    "p_query_text": query,
                    "p_query_embedding": vector,
                    "p_match_count": settings.website_candidate_top_k,
                    "p_embedding_model": embedding_model_id(),
                },
            )
            response.raise_for_status()
            rows = response.json()
            if rows:
                result = self._format_results(rows, limit, query)
                self._log_search(query, started, result)
                return result
        except (ValueError, RuntimeError, httpx.HTTPError) as exc:
            # Keep keyword retrieval available when embeddings are unconfigured or down.
            logger.info("Hybrid website search unavailable; using keyword search (%s)", type(exc).__name__)
        result = self._keyword_search(query, limit)
        self._log_search(query, started, result)
        return result

    @staticmethod
    def _log_search(query: str, started: float, result: dict) -> None:
        del query
        logger.info(
            "Website hybrid search completed",
            extra={
                "result_count": len(result.get("results", [])),
                "status": result.get("status", "unknown"),
                "duration_seconds": round(time.monotonic() - started, 3),
            },
        )

    def _keyword_search(self, query: str, limit: int) -> dict:
        terms = list(
            dict.fromkeys(
                word
                for word in re.findall(r"[^\W_]+", query.casefold())
                if len(word) > 1 and word not in STOP_WORDS
            )
        )[:32]
        if not terms:
            return {"status": "no_matches", "results": []}

        # The tokens come from a restrictive word-only expression, so they cannot
        # inject Postgres search operators. OR keeps the old keyword-search behavior.
        safe_query = " OR ".join(terms)
        response = self.client.post(
            f"{self.base_url}/rpc/search_knowledge_chunks",
            headers=self.headers,
            json={"p_query": safe_query, "p_limit": min(limit * 10, 100)},
        )
        response.raise_for_status()
        rows = response.json()

        if not rows:
            existence = self.client.get(
                f"{self.base_url}/knowledge_chunks",
                headers=self.headers,
                params={"select": "chunk_id", "limit": "1"},
            )
            existence.raise_for_status()
            if not existence.json():
                return {"status": "not_indexed", "results": []}

        return self._format_results(rows, limit, query)

    def _format_results(self, rows: list[dict], limit: int, query: str) -> dict:
        results = []
        per_source = Counter()
        for row in rows:
            source_url = row["source_url"]
            if per_source[source_url] >= 2:
                continue
            per_source[source_url] += 1
            page = row.get("pdf_page")
            results.append(
                {
                    "citation_id": f"iitkgp-{row['chunk_id']}",
                    "title": row["title"],
                    "section": row.get("section", ""),
                    "url": source_url + (f"#page={page}" if page else ""),
                    "text": row["content"],
                    "fetched_at": row["fetched_at"],
                    "page": page,
                }
            )
        results = self.reranker.rerank(query, results, limit=limit)
        return {"status": "ok" if results else "no_matches", "results": results}
