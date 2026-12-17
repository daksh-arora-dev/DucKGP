"""PostgREST storage for the shared website-crawl queue and run history."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx

from kgp_student_assistant.core.config import settings


class SupabaseCrawlState:
    """Read and write crawler progress in the server-only Supabase tables."""

    def __init__(self, client: httpx.Client):
        if not settings.supabase_url or not settings.supabase_secret_key:
            raise ValueError(
                "SUPABASE_URL and SUPABASE_SECRET_KEY must be set to use the shared crawl queue."
            )
        self.client = client
        self.base_url = settings.supabase_url.rstrip("/") + "/rest/v1"
        self.headers = {
            "apikey": settings.supabase_secret_key,
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        payload: Any = None,
        prefer: str | None = None,
    ) -> tuple[Any, httpx.Response]:
        headers = dict(self.headers)
        if prefer:
            headers["Prefer"] = prefer
        response = self.client.request(
            method,
            f"{self.base_url}/{table}",
            headers=headers,
            params=params,
            json=payload,
        )
        response.raise_for_status()
        body = response.json() if response.content else []
        return body, response

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def start_run(
        self, seeds: list[str], max_pages: int, max_depth: int, started_by: str = "manual"
    ) -> str:
        """Create a run row. Mark a crawl stuck for two hours as failed first."""
        now = self._now()
        stale_before = (now - timedelta(hours=2)).isoformat()
        self._request(
            "PATCH",
            "crawl_runs",
            params={"status": "eq.running", "started_at": f"lt.{stale_before}"},
            payload={
                "status": "failed",
                "finished_at": now.isoformat(),
                "error_summary": "Recovered stale crawl run after worker interruption.",
            },
            prefer="return=minimal",
        )
        rows, _ = self._request(
            "POST",
            "crawl_runs",
            payload={
                "status": "running",
                "started_by": started_by,
                "seed_urls": seeds,
                "max_pages": max_pages,
                "max_depth": max_depth,
            },
            prefer="return=representation",
        )
        if not rows:
            raise RuntimeError("Supabase did not return the new crawl run ID.")
        return str(UUID(rows[0]["run_id"]))

    def enqueue_urls(self, urls: list[tuple[str, int]]) -> None:
        """Insert unseen URLs as pending; leave existing page status untouched."""
        unique: dict[str, int] = {}
        for url, depth in urls:
            unique[url] = min(depth, unique.get(url, depth))
        if not unique:
            return
        rows = [{"url": url, "depth": depth, "status": "pending"} for url, depth in unique.items()]
        self._request(
            "POST",
            "knowledge_pages",
            params={"on_conflict": "url"},
            payload=rows,
            prefer="resolution=ignore-duplicates,return=minimal",
        )

    def schedule_due_pages(self, revisit_after_hours: int) -> None:
        """Make old successful or failed pages eligible for another fetch."""
        cutoff = (self._now() - timedelta(hours=revisit_after_hours)).isoformat()
        for status, timestamp_column in (
            ("visited", "last_fetched_at"),
            ("failed", "last_attempt_at"),
        ):
            self._request(
                "PATCH",
                "knowledge_pages",
                params={
                    "status": f"eq.{status}",
                    timestamp_column: f"lt.{cutoff}",
                },
                payload={"status": "pending", "updated_at": self._now().isoformat()},
                prefer="return=minimal",
            )
        # If a worker stopped mid-fetch, put those rows back into the queue.
        self._request(
            "PATCH",
            "knowledge_pages",
            params={"status": "eq.fetching"},
            payload={"status": "pending", "updated_at": self._now().isoformat()},
            prefer="return=minimal",
        )

    def pending_pages(self, limit: int) -> list[dict[str, Any]]:
        rows, _ = self._request(
            "GET",
            "knowledge_pages",
            params={
                "select": "url,depth,attempts",
                "status": "eq.pending",
                # Process never-attempted URLs first. This prevents a large
                # site's daily revisit batch from starving newly discovered links.
                "order": "attempts.asc,first_seen_at.asc,depth.asc",
                "limit": str(limit),
            },
        )
        return rows

    def set_page(self, url: str, values: dict[str, Any]) -> None:
        values["updated_at"] = self._now().isoformat()
        self._request(
            "PATCH",
            "knowledge_pages",
            params={"url": f"eq.{url}"},
            payload=values,
            prefer="return=minimal",
        )

    def record_links(
        self,
        source_url: str,
        targets: list[str],
        depth: int,
        run_id: str,
    ) -> list[dict[str, str]]:
        """Save observed links and add their target URLs to the pending queue."""
        unique_targets = list(dict.fromkeys(target for target in targets if target != source_url))
        if not unique_targets:
            return []
        now = self._now().isoformat()
        link_rows = [
            {
                "source_url": source_url,
                "target_url": target,
                "last_seen_at": now,
                "discovered_in_run_id": run_id,
            }
            for target in unique_targets
        ]
        self._request(
            "POST",
            "knowledge_links",
            params={"on_conflict": "source_url,target_url"},
            payload=link_rows,
            prefer="resolution=merge-duplicates,return=minimal",
        )
        self.enqueue_urls([(target, depth) for target in unique_targets])
        return [{"from": source_url, "to": target} for target in unique_targets]

    def pending_snapshot(self, limit: int = 1000) -> tuple[list[str], int]:
        rows, response = self._request(
            "GET",
            "knowledge_pages",
            params={
                "select": "url",
                "status": "eq.pending",
                "order": "attempts.asc,first_seen_at.asc,depth.asc",
                "limit": str(limit),
            },
            prefer="count=exact",
        )
        content_range = response.headers.get("content-range", "")
        try:
            total = int(content_range.rsplit("/", 1)[1])
        except (IndexError, ValueError):
            total = len(rows)
        return [row["url"] for row in rows], total

    def finish_run(
        self,
        run_id: str,
        *,
        status: str,
        visited_count: int,
        skipped_count: int,
        pending_count: int,
        errors: list[str],
        details: dict[str, Any],
    ) -> None:
        self._request(
            "PATCH",
            "crawl_runs",
            params={"run_id": f"eq.{run_id}"},
            payload={
                "status": status,
                "finished_at": self._now().isoformat(),
                "visited_count": visited_count,
                "skipped_count": skipped_count,
                "pending_count": pending_count,
                "error_count": len(errors),
                "details": details,
                "error_summary": "; ".join(errors[:5]) or None,
            },
            prefer="return=minimal",
        )
