"""Run private Gmail indexing jobs: python -m kgp_student_assistant.knowledge.gmail_worker."""

import asyncio
import logging

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.integrations.gmail import admin_db
from kgp_student_assistant.knowledge.gmail_sync import process_gmail_job

logger = logging.getLogger(__name__)


async def _claim_next_job() -> dict | None:
    jobs = await admin_db(
        "POST", "rpc/claim_next_gmail_job",
        payload={"p_stale_minutes": settings.gmail_sync_stale_job_minutes},
    )
    return jobs[0] if jobs else None


async def _worker_loop(worker_number: int) -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            try:
                job = await _claim_next_job()
                if job:
                    await process_gmail_job(client, job)
                    continue
            except (httpx.HTTPError, OSError, RuntimeError) as exc:
                logger.warning(
                    "Gmail worker could not claim or process a job",
                    extra={"worker": worker_number, "error_type": type(exc).__name__},
                )
            await asyncio.sleep(settings.gmail_sync_job_poll_seconds)


async def run_workers() -> None:
    """Run a configured number of independent, database-coordinated workers."""
    count = max(1, settings.gmail_sync_max_concurrency)
    await asyncio.gather(*(_worker_loop(number) for number in range(count)))


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(run_workers())
    except KeyboardInterrupt:
        logger.info("Gmail indexing workers stopped")


if __name__ == "__main__":
    main()
