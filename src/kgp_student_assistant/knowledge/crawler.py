"""Bounded, resumable crawling for the public IIT KGP website."""

import json
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser
from uuid import uuid4

import httpx

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge.documents import Document, extract_html, extract_pdf

HOME_URL = "https://www.iitkgp.ac.in/"
ALLOWED_HOSTS = {"iitkgp.ac.in", "www.iitkgp.ac.in"}
USER_AGENT = "DucKGP-Knowledge/0.1"
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
MAX_CRAWL_DEPTH = 10
REVISIT_AFTER_HOURS = 3
SKIPPED_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".ico", ".webp", ".css", ".js",
    ".zip", ".mp4", ".mp3", ".xlsx", ".docx", ".pptx", ".woff", ".woff2",
}


def official_url(value: str, base: str = HOME_URL) -> str | None:
    """Normalize a URL, allowing only the public IIT KGP website and www alias."""
    try:
        parts = urlsplit(urljoin(base, value.strip()))
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname not in ALLOWED_HOSTS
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
        return urlunsplit(("https", parts.hostname, parts.path or "/", query, ""))
    except ValueError:
        return None


@dataclass
class CrawlResult:
    documents: list[Document] = field(default_factory=list)
    visited: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    visited_urls: list[str] = field(default_factory=list)
    discovered_links: list[dict[str, str]] = field(default_factory=list)
    pending_urls: list[str] = field(default_factory=list)
    state_path: str = ""


class WebsiteCrawler:
    """Fetch pages in bounded batches and persist the remaining URL queue as JSON."""

    def __init__(
        self,
        client: httpx.Client,
        delay: float = 1.0,
        state_path: Path | None = None,
        revisit_after_hours: int = REVISIT_AFTER_HOURS,
    ):
        self.client = client
        self.delay = delay
        self.state_path = state_path or settings.rag_index_path.with_name("crawl_state.json")
        self.revisit_after = timedelta(hours=revisit_after_hours)
        self.robots: dict[str, RobotFileParser] = {}
        self.state = self._load_state()

    def _load_state(self) -> dict:
        if not self.state_path.exists():
            return {"version": 1, "pages": {}, "links": [], "runs": []}
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or not isinstance(state.get("pages"), dict):
                raise ValueError("crawl state must contain a pages object")
            state.setdefault("version", 1)
            state.setdefault("links", [])
            state.setdefault("runs", [])
            return state
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Could not read crawl state file {self.state_path}: {exc}") from exc

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self.state, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        temporary.replace(self.state_path)

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _time(value: str | None) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None

    def _remember_url(
        self, url: str, depth: int, discovered_from: str | None, now: str
    ) -> bool:
        """Add a newly discovered URL to persistent state; return True if new."""
        pages = self.state["pages"]
        page = pages.get(url)
        is_new = page is None
        if is_new:
            pages[url] = {
                "status": "pending",
                "depth": depth,
                "first_seen_at": now,
                "last_seen_at": now,
                "last_attempt_at": None,
                "last_fetched_at": None,
                "attempts": 0,
                "final_url": None,
                "content_type": None,
                "last_error": None,
            }
        else:
            page["last_seen_at"] = now
            page["depth"] = min(int(page.get("depth", depth)), depth)

        if discovered_from:
            edge = {"from": discovered_from, "to": url}
            if edge not in self.state["links"]:
                self.state["links"].append(edge)
        return is_new

    def _schedule_due_pages(self, now: datetime) -> None:
        """Put old visited pages and old failures back into the pending queue."""
        for page in self.state["pages"].values():
            # A process may have stopped while a page was marked as fetching.
            if page.get("status") == "fetching":
                page["status"] = "pending"
            timestamp = self._time(page.get("last_attempt_at"))
            if page.get("status") in {"visited", "failed"} and timestamp:
                if now - timestamp >= self.revisit_after:
                    page["status"] = "pending"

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
                    target = official_url(response.headers.get("location", ""), url)
                    if not target:
                        raise ValueError("Redirect left the allowed IIT KGP website.")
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

    def crawl(self, seeds: list[str], max_pages: int = 100, max_depth: int = 2) -> CrawlResult:
        if not 1 <= max_pages <= 1000 or not 0 <= max_depth <= MAX_CRAWL_DEPTH:
            raise ValueError(f"Use 1-1000 pages and a crawl depth between 0 and {MAX_CRAWL_DEPTH}.")
        urls = [official_url(seed) for seed in seeds]
        if not urls or any(url is None for url in urls):
            raise ValueError("Seeds must be public URLs on iitkgp.ac.in or www.iitkgp.ac.in.")

        now = datetime.now(UTC)
        now_text = now.isoformat()
        self._schedule_due_pages(now)
        for seed in dict.fromkeys(urls):
            self._remember_url(seed, 0, None, now_text)
            page = self.state["pages"][seed]
            if page.get("status") in {"visited", "failed"}:
                last_attempt = self._time(page.get("last_attempt_at"))
                if last_attempt is None or now - last_attempt >= self.revisit_after:
                    page["status"] = "pending"

        run_id = str(uuid4())
        run = {
            "id": run_id,
            "started_at": now_text,
            "finished_at": None,
            "seeds": list(dict.fromkeys(urls)),
            "max_pages": max_pages,
            "max_depth": max_depth,
            "visited_urls": [],
            "discovered_links": [],
            "errors": [],
            "pending_count": 0,
        }
        self.state["runs"].append(run)
        self.state["runs"] = self.state["runs"][-100:]
        self._save_state()

        pages = self.state["pages"]
        pending = [
            (url, int(page.get("depth", 0)))
            for url, page in pages.items()
            if page.get("status") == "pending"
        ]
        pending.sort(
            key=lambda item: (
                pages[item[0]].get("last_fetched_at") is not None,
                pages[item[0]].get("last_fetched_at") or pages[item[0]].get("first_seen_at", ""),
                item[1],
                item[0],
            )
        )
        queue = deque(pending)
        queued = {url for url, _ in pending}
        result = CrawlResult(state_path=str(self.state_path))
        completed_this_run: set[str] = set()
        discovery_budget = max_pages * 10
        new_urls_this_run = 0

        while queue and result.visited < max_pages:
            url, depth = queue.popleft()
            queued.discard(url)
            if url in completed_this_run:
                continue
            completed_this_run.add(url)
            page = pages[url]
            result.visited += 1
            result.visited_urls.append(url)
            page["status"] = "fetching"
            page["attempts"] = int(page.get("attempts", 0)) + 1
            page["last_attempt_at"] = self._now()
            page["last_error"] = None
            self._save_state()

            try:
                final_url, content, content_type = self._download(url)
                fetched_at = self._now()
                page["final_url"] = final_url
                page["content_type"] = content_type
                page["last_fetched_at"] = fetched_at

                if "application/pdf" in content_type or content.startswith(b"%PDF-"):
                    documents = extract_pdf(content, final_url, fetched_at)
                    links = []
                elif "text/html" in content_type or "application/xhtml+xml" in content_type:
                    html = httpx.Response(
                        200, headers={"content-type": content_type}, content=content
                    ).text
                    documents, links = extract_html(html, final_url, fetched_at)
                else:
                    page["status"] = "skipped"
                    result.skipped += 1
                    self._save_state()
                    continue

                readable = [document for document in documents if document.text.strip()]
                result.documents.extend(readable)
                page["status"] = "visited"
                if not readable:
                    message = f"{final_url}: no extractable text (OCR is not enabled)."
                    page["last_error"] = message
                    result.errors.append(message)

                if depth < max_depth:
                    for link in links:
                        target = official_url(link, final_url)
                        if not target:
                            continue
                        edge = {"from": final_url, "to": target}
                        if edge not in self.state["links"]:
                            self.state["links"].append(edge)
                        result.discovered_links.append(edge)
                        is_new = target not in pages
                        if is_new and new_urls_this_run >= discovery_budget:
                            continue
                        self._remember_url(target, depth + 1, final_url, fetched_at)
                        if is_new:
                            new_urls_this_run += 1
                        target_page = pages[target]
                        if target_page.get("status") == "pending" and target not in queued:
                            queue.append((target, int(target_page.get("depth", depth + 1))))
                            queued.add(target)
                self._save_state()
            except (httpx.HTTPError, ValueError, OSError) as exc:
                message = f"{url}: {exc}"
                page["status"] = "failed"
                page["last_error"] = str(exc)
                result.errors.append(message)
                self._save_state()

        result.pending_urls = sorted(
            url for url, page in pages.items() if page.get("status") == "pending"
        )
        run["finished_at"] = self._now()
        run["visited_urls"] = result.visited_urls
        run["discovered_links"] = result.discovered_links
        run["errors"] = result.errors
        run["pending_count"] = len(result.pending_urls)
        self._save_state()
        return result
