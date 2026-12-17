"""Refresh the configured public website index."""

import argparse
import json

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.crawler import WebsiteCrawler, configured_seed_urls
from kgp_student_assistant.knowledge.embedding_worker import try_process_pending_embeddings
from kgp_student_assistant.knowledge.index import SupabaseWebsiteIndex


def refresh(args: argparse.Namespace) -> dict:
    with httpx.Client(timeout=30) as client:
        result = WebsiteCrawler(client).crawl(
            args.urls or configured_seed_urls(),
            max_pages=args.max_pages or settings.website_max_pages_per_run,
            max_depth=args.depth if args.depth is not None else settings.website_max_depth,
            started_by="schedule" if args.scheduled else "manual",
        )
        # Process embeddings even when this crawl batch found no new readable
        # pages; a previous run may have left embedding work queued.
        chunks = SupabaseWebsiteIndex(client).update(result.documents) if result.documents else 0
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
    parser = argparse.ArgumentParser(description="Index configured public websites and PDFs.")
    parser.add_argument("--url", dest="urls", action="append", help="Seed URL; may be repeated.")
    parser.add_argument("--max-pages", type=int, help="Fetch at most this many URLs.")
    parser.add_argument("--depth", type=int, help="Follow links up to this depth.")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        report = refresh(args)
    except (ValueError, RuntimeError, httpx.HTTPError, OSError) as exc:
        parser.exit(1, f"Index refresh failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
