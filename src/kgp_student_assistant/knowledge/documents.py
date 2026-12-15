"""Text extraction and chunking for public institute pages."""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from io import BytesIO


@dataclass(frozen=True)
class Document:
    url: str
    title: str
    text: str
    fetched_at: str
    page: int | None = None


class _PageParser(HTMLParser):
    """Keep visible text and links, preferring a page's main/article content."""

    ignored_tags = frozenset(
        {"head", "script", "style", "nav", "header", "footer", "noscript", "form"}
    )
    block_tags = frozenset({"p", "div", "li", "section", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "td"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title: list[str] = []
        self.links: list[str] = []
        self.text: list[str] = []
        self.main_text: list[str] = []
        self.hidden: list[str] = []
        self.in_title = False
        self.in_main = 0

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag == "a":
            self.links.extend(value for key, value in attrs if key == "href" and value)
        if tag in self.ignored_tags:
            self.hidden.append(tag)
        if not self.hidden:
            if tag in {"main", "article"}:
                self.in_main += 1
            if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                self.text.append("\n## ")
                if self.in_main:
                    self.main_text.append("\n## ")
            elif tag in self.block_tags:
                self.handle_data("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if not self.hidden:
            if tag in self.block_tags or tag in {"main", "article"}:
                self.handle_data("\n")
            if tag in {"main", "article"}:
                self.in_main = max(0, self.in_main - 1)
        if tag in self.hidden:
            last = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
            del self.hidden[last:]

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif not self.hidden:
            self.text.append(data)
            if self.in_main:
                self.main_text.append(data)


def extract_html(html: str, url: str, fetched_at: str) -> tuple[list[Document], list[str]]:
    parser = _PageParser()
    parser.feed(html)
    title = " ".join("".join(parser.title).split()) or url
    raw_text = "".join(parser.main_text).strip() or "".join(parser.text)
    text = "\n".join(line for raw in raw_text.splitlines() if (line := " ".join(raw.split())))
    return [Document(url, title, text, fetched_at)], parser.links


def extract_pdf(content: bytes, url: str, fetched_at: str) -> list[Document]:
    # Keep HTML ingestion and search usable even before PDF support is installed.
    try:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError
    except ImportError as exc:
        raise ValueError("PDF support requires pypdf; reinstall the project dependencies.") from exc
    try:
        reader = PdfReader(BytesIO(content))
        title = str((reader.metadata or {}).get("/Title") or url.rsplit("/", 1)[-1])
        return [
            Document(url, title, page.extract_text() or "", fetched_at, number)
            for number, page in enumerate(reader.pages, start=1)
        ]
    except PyPdfError as exc:
        raise ValueError(f"Could not extract PDF text: {exc}") from exc


def chunk_text(text: str, size: int = 1800, overlap: int = 250) -> list[str]:
    """Keep chunks bounded, with shared context at their boundaries."""
    if not 0 <= overlap < size:
        raise ValueError("Chunk overlap must be smaller than the chunk size.")
    text = re.sub(r"[ \t]+", " ", text).strip()
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = max(text.rfind("\n", start, end), text.rfind(" ", start, end))
            if boundary > start + size // 2:
                end = boundary
        if chunk := text[start:end].strip():
            chunks.append(chunk)
        if end == len(text):
            break
        start = max(start + 1, end - overlap)
    return chunks


def chunk_by_section(
    text: str,
    target_tokens: int = 400,
    overlap_tokens: int = 60,
) -> list[tuple[str, str]]:
    """Split text around extracted headings, then into overlapping word-sized chunks.

    The crawler marks HTML headings as ``## Heading``. A rough word count is
    used as a portable token-size estimate so this code needs no tokenizer model.
    """
    if target_tokens < 1 or not 0 <= overlap_tokens < target_tokens:
        raise ValueError("Chunk size must be positive and overlap smaller than chunk size.")

    sections: list[tuple[str, list[str]]] = []
    current_title = ""
    current_lines: list[str] = []
    for line in text.splitlines():
        clean = " ".join(line.split())
        if not clean:
            continue
        if clean.startswith("## "):
            if current_lines:
                sections.append((current_title, current_lines))
            current_title = clean[3:].strip()
            current_lines = []
        else:
            current_lines.append(clean)
    if current_lines:
        sections.append((current_title, current_lines))

    chunks: list[tuple[str, str]] = []
    for section, lines in sections:
        words = " ".join(lines).split()
        start = 0
        while start < len(words):
            end = min(start + target_tokens, len(words))
            content = " ".join(words[start:end]).strip()
            if content:
                chunks.append((section, content))
            if end == len(words):
                break
            start = end - overlap_tokens
    return chunks
