"""Refresh the official website index: python -m kgp_student_assistant.knowledge.ingest."""

import argparse
import json

import httpx

from kgp_student_assistant.knowledge.crawler import HOME_URL, WebsiteCrawler
from kgp_student_assistant.knowledge.embedding_worker import try_process_pending_embeddings
from kgp_student_assistant.knowledge.index import SupabaseWebsiteIndex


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
        chunks = SupabaseWebsiteIndex(client).update(result.documents)
        embedding_report = try_process_pending_embeddings(client)
    return {
        "sources_updated": len({document.url for document in result.documents}),
        "chunks_written": chunks,
        "embeddings": embedding_report,
        "visited": result.visited,
        "visited_urls": result.visited_urls,
        "discovered_links": result.discovered_links,
        "pending_count": result.pending_count,
        "pending_urls": result.pending_urls,
        "crawl_run_id": result.run_id,
        "skipped": result.skipped,
        "errors": result.errors,
        "index_backend": "supabase",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Index public IIT KGP HTML pages and PDFs.")
    parser.add_argument("--url", dest="urls", action="append", help="Seed URL; may be repeated.")
    parser.add_argument("--max-pages", type=int, default=100, help="Fetch at most this many URLs.")
    parser.add_argument("--depth", type=int, default=10, help="Follow links up to this depth.")
    args = parser.parse_args()
    try:
        report = refresh(args)
    except (ValueError, RuntimeError, httpx.HTTPError, OSError) as exc:
        parser.exit(1, f"Index refresh failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
