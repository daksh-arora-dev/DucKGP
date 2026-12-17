"""Run website ingestion in batches and save a report for every batch."""

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.crawler import WebsiteCrawler, configured_seed_urls
from kgp_student_assistant.knowledge.embedding_worker import try_process_pending_embeddings
from kgp_student_assistant.knowledge.index import SupabaseWebsiteIndex

MAX_BATCHES = 100
MAX_PAGES_PER_BATCH = settings.website_max_pages_per_run
MAX_DEPTH = settings.website_max_depth

# Prevent the daily refresh rule from re-queuing pages
# while this bulk backfill is running.
REVISIT_AFTER_HOURS = 10 * 365 * 24

REPORTS_FILE = Path("data/knowledge/ingest_batch_reports.jsonl")


def save_report(report: dict) -> None:
    """Append one complete batch report to the JSONL log."""
    REPORTS_FILE.parent.mkdir(parents=True, exist_ok=True)

    with REPORTS_FILE.open("a", encoding="utf-8") as file:
        file.write(json.dumps(report, ensure_ascii=False) + "\n")


def main() -> None:
    with httpx.Client(timeout=30) as client:
        for batch_number in range(1, MAX_BATCHES + 1):
            crawler = WebsiteCrawler(
                client,
                revisit_after_hours=REVISIT_AFTER_HOURS,
            )

            result = crawler.crawl(
                configured_seed_urls(),
                max_pages=MAX_PAGES_PER_BATCH,
                max_depth=MAX_DEPTH,
            )

            # A batch can have errors and no readable documents.
            # Still save its crawl report and continue through pending URLs.
            chunks_written = 0
            if result.documents:
                chunks_written = SupabaseWebsiteIndex(client).update(
                    result.documents
                )
            embedding_report = try_process_pending_embeddings(client)

            report = {
                "batch": batch_number,
                "timestamp": datetime.now(UTC).isoformat(),
                "crawl_run_id": result.run_id,
                "visited": result.visited,
                "visited_urls": result.visited_urls,
                "discovered_links": result.discovered_links,
                "pending_count": result.pending_count,
                "pending_urls": result.pending_urls,
                "skipped": result.skipped,
                "errors": result.errors,
                "chunks_written": chunks_written,
                "embeddings": embedding_report,
            }
            save_report(report)

            print(
                f"Batch {batch_number}: "
                f"visited {result.visited}, "
                f"pending {result.pending_count}, "
                f"errors {len(result.errors)}"
            )

            for error in result.errors:
                print(f"  Issue: {error}")

            if result.pending_count == 0:
                print("No pending URLs remain.")
                print(f"Full batch reports saved to: {REPORTS_FILE}")
                return

            # Stop if the queue says work remains but this batch processed none.
            if result.visited == 0:
                print(
                    "Stopping: URLs are pending, but this batch processed none. "
                    "Check Supabase and the saved report."
                )
                print(f"Reports saved to: {REPORTS_FILE}")
                return

    print(f"Stopped at the safety limit of {MAX_BATCHES} batches.")
    print(f"Run the script again to continue. Reports are in: {REPORTS_FILE}")


if __name__ == "__main__":
    main()
