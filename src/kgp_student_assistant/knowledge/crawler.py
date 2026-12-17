"""Bounded, resumable crawling for explicitly configured public websites."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import ip_address
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from kgp_student_assistant.knowledge.documents import Document, extract_html, extract_pdf
from kgp_student_assistant.knowledge.state_store import SupabaseCrawlState

HOME_URL = "https://www.iitkgp.ac.in/"
DEFAULT_ALLOWED_HOSTS = {"iitkgp.ac.in", "www.iitkgp.ac.in"}
USER_AGENT = "DucKGP-Knowledge/0.1"
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
MAX_CRAWL_DEPTH = 10
REVISIT_AFTER_HOURS = 24
SKIPPED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".ico", ".webp", ".css", ".js",
    ".zip", ".mp4", ".mp3", ".xlsx", ".docx", ".pptx", ".woff", ".woff2",
}


def _public_hostname(hostname: str | None) -> str | None:
    if not hostname:
        return None
    host = hostname.rstrip(".").lower()
    try:
        ip_address(host)
        return None
    except ValueError:
        pass
    if "." not in host or host.endswith((".localhost", ".local", ".internal", ".test")):
        return None
    return host


def normalize_site_url(
    value: str,
    base: str = HOME_URL,
    allowed_hosts: set[str] | None = None,
) -> str | None:
    """Normalize a URL only when its exact host is in the configured seed allowlist."""
    try:
        parts = urlsplit(urljoin(base, value.strip()))
        hostname = _public_hostname(parts.hostname)
        hosts = allowed_hosts if allowed_hosts is not None else DEFAULT_ALLOWED_HOSTS
        if (
            parts.scheme not in {"http", "https"}
            or hostname not in hosts
            or parts.username is not None
            or parts.password is not None
            or parts.port not in {None, 80, 443}
            or "\\" in value
        ):
            return None
        if any(parts.path.lower().endswith(ext) for ext in SKIPPED_EXTENSIONS):
            return None
        query = urlencode(
            sorted(
                (key, val)
                for key, val in parse_qsl(parts.query, keep_blank_values=True)
                if not key.lower().startswith("utm_")
            )
        )
        return urlunsplit(("https", hostname, parts.path or "/", query, ""))
    except ValueError:
        return None


def official_url(value: str, base: str = HOME_URL) -> str | None:
    """Backward-compatible URL normalizer for the official IIT KGP domain."""
    return normalize_site_url(value, base, DEFAULT_ALLOWED_HOSTS)


def configured_seed_urls(value: str | None = None) -> list[str]:
    """Read comma- or newline-separated public seed URLs from one setting."""
    from kgp_student_assistant.core.config import settings

    raw = settings.website_seed_urls if value is None else value
    return list(dict.fromkeys(
        seed.strip()
        for seed in raw.replace("\n", ",").split(",")
        if seed.strip()
    ))


@dataclass
class CrawlResult:
    documents: list[Document] = field(default_factory=list)
    visited: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    visited_urls: list[str] = field(default_factory=list)
    discovered_links: list[dict[str, str]] = field(default_factory=list)
    pending_urls: list[str] = field(default_factory=list)
    pending_count: int = 0
    run_id: str = ""


class WebsiteCrawler:
    """Fetch bounded batches and persist shared crawl progress in Supabase."""

    def __init__(
        self,
        client: httpx.Client,
        delay: float | None = None,
        revisit_after_hours: int | None = None,
    ):
        self.client = client
        from kgp_student_assistant.core.config import settings

        self.delay = settings.website_crawl_delay_seconds if delay is None else delay
        self.revisit_after_hours = (
            settings.website_revisit_after_hours
            if revisit_after_hours is None
            else revisit_after_hours
        )
        self.state_store = SupabaseCrawlState(client)
        self.robots: dict[str, RobotFileParser] = {}
        self.allowed_hosts: set[str] = set(DEFAULT_ALLOWED_HOSTS)

    def _download(self, url: str, *, check_robots: bool = True) -> tuple[str, bytes, str]:
        for _ in range(6):
            if check_robots:
                policy = self._robots_for(url)
                if not policy.can_fetch(USER_AGENT, url):
                    raise ValueError(f"Disallowed by robots.txt: {url}")
                delay = max(self.delay, policy.crawl_delay(USER_AGENT) or 0)
                if delay:
                    time.sleep(delay)
            with self.client.stream(
                "GET", url, follow_redirects=False, headers={"User-Agent": USER_AGENT}
            ) as response:
                if response.is_redirect:
                    target = normalize_site_url(
                        response.headers.get("location", ""), url, self.allowed_hosts
                    )
                    if not target:
                        raise ValueError("Redirect left the configured seed websites.")
                    url = target
                    continue
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_DOWNLOAD_BYTES:
                        raise ValueError("Download exceeded the 15 MB limit.")
                return url, bytes(body), response.headers.get("content-type", "").lower()
        raise ValueError("Too many redirects.")

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self.robots:
            policy = RobotFileParser()
            try:
                _, content, _ = self._download(origin + "/robots.txt", check_robots=False)
                policy.parse(content.decode("utf-8", errors="replace").splitlines())
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 404:
                    raise
                policy.parse([])
            self.robots[origin] = policy
        return self.robots[origin]

    def crawl(
        self,
        seeds: list[str],
        max_pages: int = 100,
        max_depth: int = 2,
        *,
        started_by: str = "manual",
    ) -> CrawlResult:
        if not 1 <= max_pages <= 1000 or not 0 <= max_depth <= MAX_CRAWL_DEPTH:
            raise ValueError(f"Use 1-1000 pages and a crawl depth between 0 and {MAX_CRAWL_DEPTH}.")
        seed_hosts = {
            host
            for seed in seeds
            if (host := _public_hostname(urlsplit(urljoin(HOME_URL, seed.strip())).hostname))
        }
        self.allowed_hosts = seed_hosts
        urls = [normalize_site_url(seed, HOME_URL, self.allowed_hosts) for seed in seeds]
        if not urls or not seed_hosts or any(url is None for url in urls):
            raise ValueError(
                "Seeds must be public HTTP(S) URLs with a public hostname. "
                "Only the exact hosts in the seed list will be crawled."
            )
        seeds = list(dict.fromkeys(urls))
        run_id = self.state_store.start_run(seeds, max_pages, max_depth, started_by=started_by)
        result = CrawlResult(run_id=run_id)

        try:
            self.state_store.schedule_due_pages(self.revisit_after_hours)
            self.state_store.enqueue_urls([(url, 0) for url in seeds])
            # Work only on the batch claimed at the start of this run.
            # Newly found links stay pending for the next scheduled shift.
            batch = self.state_store.pending_pages(max_pages)

            for page in batch:
                url = page["url"]
                if _public_hostname(urlsplit(url).hostname) not in self.allowed_hosts:
                    self.state_store.set_page(
                        url,
                        {
                            "status": "skipped",
                            "last_error": "Seed host is not currently configured.",
                        },
                    )
                    result.skipped += 1
                    continue
                depth = int(page["depth"])
                result.visited += 1
                result.visited_urls.append(url)
                attempted_at = datetime.now(UTC).isoformat()
                self.state_store.set_page(
                    url,
                    {
                        "status": "fetching",
                        "attempts": int(page.get("attempts", 0)) + 1,
                        "last_attempt_at": attempted_at,
                        "last_run_id": run_id,
                        "last_error": None,
                    },
                )

                try:
                    final_url, content, content_type = self._download(url)
                    fetched_at = datetime.now(UTC).isoformat()
                    if "application/pdf" in content_type or content.startswith(b"%PDF-"):
                        documents = extract_pdf(content, final_url, fetched_at)
                        links = []
                    elif "text/html" in content_type or "application/xhtml+xml" in content_type:
                        html = httpx.Response(
                            200, headers={"content-type": content_type}, content=content
                        ).text
                        documents, links = extract_html(html, final_url, fetched_at)
                    else:
                        self.state_store.set_page(
                            url,
                            {
                                "status": "skipped",
                                "final_url": final_url,
                                "content_type": content_type,
                                "last_fetched_at": fetched_at,
                            },
                        )
                        result.skipped += 1
                        continue

                except (httpx.HTTPError, ValueError, OSError) as exc:
                    message = f"{url}: {exc}"
                    self.state_store.set_page(
                        url, {"status": "failed", "last_error": str(exc)}
                    )
                    result.errors.append(message)
                    continue

                readable = [document for document in documents if document.text.strip()]
                result.documents.extend(readable)
                page_values: dict[str, Any] = {
                    "status": "visited",
                    "final_url": final_url,
                    "content_type": content_type,
                    "last_fetched_at": fetched_at,
                    "last_error": None,
                }
                if not readable:
                    message = f"{final_url}: no extractable text (OCR is not enabled)."
                    page_values["last_error"] = message
                    result.errors.append(message)
                self.state_store.set_page(url, page_values)

                if depth < max_depth and links:
                    targets = list(
                        dict.fromkeys(
                            target
                            for link in links
                            if (
                                target := normalize_site_url(
                                    link, final_url, self.allowed_hosts
                                )
                            ) is not None
                        )
                    )
                    result.discovered_links.extend(
                        self.state_store.record_links(
                            final_url, targets, depth + 1, run_id
                        )
                    )

            result.pending_urls, result.pending_count = self.state_store.pending_snapshot()
            status = "succeeded" if not result.errors else (
                "partial" if result.documents else "failed"
            )
            self.state_store.finish_run(
                run_id,
                status=status,
                visited_count=result.visited,
                skipped_count=result.skipped,
                pending_count=result.pending_count,
                errors=result.errors,
                details={
                    "visited_urls": result.visited_urls,
                    "discovered_links": result.discovered_links,
                    "pending_urls_sample": result.pending_urls,
                },
            )
            return result
        except Exception as exc:
            # Leave a useful run record if a database or unexpected error stops the batch.
            try:
                pending_urls, pending_count = self.state_store.pending_snapshot()
                result.pending_urls = pending_urls
                result.pending_count = pending_count
                errors = [*result.errors, str(exc)]
                self.state_store.finish_run(
                    run_id,
                    status="failed",
                    visited_count=result.visited,
                    skipped_count=result.skipped,
                    pending_count=pending_count,
                    errors=errors,
                    details={
                        "visited_urls": result.visited_urls,
                        "discovered_links": result.discovered_links,
                        "pending_urls_sample": pending_urls,
                    },
                )
            except Exception:
                pass
            raise
