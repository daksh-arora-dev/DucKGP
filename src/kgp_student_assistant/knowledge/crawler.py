"""Bounded, same-site crawling for the public IIT KGP website."""

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from kgp_student_assistant.knowledge.documents import Document, extract_html, extract_pdf

HOME_URL = "https://www.iitkgp.ac.in/"
ALLOWED_HOSTS = {"iitkgp.ac.in", "www.iitkgp.ac.in"}
USER_AGENT = "DucKGP-Knowledge/0.1"
MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
SKIPPED_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".css",
    ".js",
    ".zip",
    ".mp4",
    ".mp3",
    ".xlsx",
    ".docx",
    ".pptx",
    ".woff",
    ".woff2",
}


def official_url(value: str, base: str = HOME_URL) -> str | None:
    """Allow only the main website and its www alias, including on redirects."""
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
        if any(parts.path.lower().endswith(extension) for extension in SKIPPED_EXTENSIONS):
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


class WebsiteCrawler:
    def __init__(self, client: httpx.Client, delay: float = 1.0):
        self.client = client
        self.delay = delay
        self.robots: dict[str, RobotFileParser] = {}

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
        if not 1 <= max_pages <= 1000 or not 0 <= max_depth <= 5:
            raise ValueError("Use 1-1000 pages and a crawl depth between 0 and 5.")
        urls = [official_url(seed) for seed in seeds]
        if not urls or any(url is None for url in urls):
            raise ValueError("Seeds must be public URLs on iitkgp.ac.in or www.iitkgp.ac.in.")
        queue = deque((url, 0) for url in dict.fromkeys(urls))
        seen = set(urls)
        completed = set()
        result = CrawlResult()
        while queue and result.visited < max_pages:
            url, depth = queue.popleft()
            result.visited += 1
            try:
                final_url, content, content_type = self._download(url)
                if final_url in completed:
                    continue
                completed.add(final_url)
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
                    result.skipped += 1
                    continue
                readable = [document for document in documents if document.text.strip()]
                result.documents.extend(readable)
                if not readable:
                    result.errors.append(f"{final_url}: no extractable text (OCR is not enabled).")
                if depth < max_depth:
                    for link in links:
                        target = official_url(link, final_url)
                        if target and target not in seen and len(seen) < max_pages * 10:
                            seen.add(target)
                            queue.append((target, depth + 1))
            except (httpx.HTTPError, ValueError, OSError) as exc:
                result.errors.append(f"{url}: {exc}")
        return result
