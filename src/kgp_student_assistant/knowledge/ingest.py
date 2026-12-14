"""Refresh the official website index: python -m kgp_student_assistant.knowledge.ingest."""

import argparse
import json
import sqlite3

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.crawler import HOME_URL, WebsiteCrawler
from kgp_student_assistant.knowledge.index import WebsiteIndex


def refresh(args: argparse.Namespace) -> dict:
    with httpx.Client(timeout=30) as client:
        result = WebsiteCrawler(client).crawl(
            args.urls or [HOME_URL], max_pages=args.max_pages, max_depth=args.depth
        )
    if not result.documents:
        raise ValueError(
            "No readable pages were fetched. The existing index was left unchanged. "
            + "; ".join(result.errors[:3])
        )
    chunks = WebsiteIndex(settings.rag_index_path).update(result.documents)
    return {
        "sources_updated": len({document.url for document in result.documents}),
        "chunks_written": chunks,
        "visited": result.visited,
        "visited_urls": result.visited_urls,
        "discovered_links": result.discovered_links,
        "pending_count": len(result.pending_urls),
        "pending_urls": result.pending_urls,
        "crawl_state_path": result.state_path,
        "skipped": result.skipped,
        "errors": result.errors,
        "index_path": str(settings.rag_index_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Index public IIT KGP HTML pages and PDFs.")
    parser.add_argument("--url", dest="urls", action="append", help="Seed URL; may be repeated.")
    parser.add_argument("--max-pages", type=int, default=100, help="Fetch at most this many URLs.")
    parser.add_argument("--depth", type=int, default=10, help="Follow links up to this depth.")
    args = parser.parse_args()
    try:
        report = refresh(args)
    except (ValueError, httpx.HTTPError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Index refresh failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
