"""A small, persistent BM25 retriever backed by SQLite FTS5."""

import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from kgp_student_assistant.knowledge.documents import Document, chunk_text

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
