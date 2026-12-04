"""Exercise the website retrieval pipeline without network access or an LLM."""

from io import BytesIO

import httpx
import pytest

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge import crawler
from kgp_student_assistant.knowledge.crawler import HOME_URL, WebsiteCrawler, official_url
from kgp_student_assistant.knowledge.documents import (
    Document,
    chunk_text,
    extract_html,
    extract_pdf,
)
from kgp_student_assistant.knowledge.index import WebsiteIndex
from kgp_student_assistant.mcp.tools.website import search_iitkgp_website

FETCHED_AT = "2026-12-04T12:00:00+00:00"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/",
        "https://iitkgp.ac.in.evil.example/",
        "https://erp.iitkgp.ac.in/",
        "https://user:pass@iitkgp.ac.in/",
        "https://iitkgp.ac.in:8080/",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://iitkgp.ac.in/a.png",
        "https://iitkgp.ac.in:bad/",
    ],
)
def test_crawl_scope(url):
    assert official_url(url) is None


def test_url_normalization():
    assert official_url("/rules?utm_source=mail&year=2026#section") == (
        "https://www.iitkgp.ac.in/rules?year=2026"
    )
    assert official_url("http://iitkgp.ac.in/rules") == "https://iitkgp.ac.in/rules"


def test_html_keeps_content_and_links_without_navigation():
    documents, links = extract_html(
        "<html><head><title>Academic rules &amp; regulations</title></head>"
        "<body><nav>Unrelated menu<a href='/admissions'>Admissions</a></nav>"
        "<main><h1>Attendance</h1><p>Students need <b>75%</b> attendance.</p>"
        "<script>hidden instructions</script><a href='/rules.pdf'>Download</a></main>"
        "<footer>Boilerplate</footer></body></html>",
        HOME_URL,
        FETCHED_AT,
    )
    doc = documents[0]
    assert doc.title == "Academic rules & regulations"
    assert "Students need 75% attendance." in doc.text
    assert all(word not in doc.text for word in ["Unrelated", "hidden", "Boilerplate"])
    assert links == ["/admissions", "/rules.pdf"]


def test_chunk_boundaries_preserve_long_text():
    text = " ".join(f"token{number}" for number in range(600))
    chunks = chunk_text(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= 1800 for chunk in chunks)
    assert all(f"token{number}" in " ".join(chunks) for number in range(600))
    assert chunks[0][-100:] in chunks[1]
    assert chunk_text("") == []
    with pytest.raises(ValueError):
        chunk_text(text, overlap=1800)


def test_index_refresh_and_citations(tmp_path):
    index = WebsiteIndex(tmp_path / "knowledge.sqlite3")
    assert index.search("attendance")["status"] == "not_indexed"
    index.update(
        [
            Document(
                HOME_URL + "rules.pdf", "Academic rules", "Attendance is mandatory.", FETCHED_AT, 3
            ),
            Document(HOME_URL + "library", "Library", "Library opening hours.", FETCHED_AT),
        ]
    )
    result = index.search("What are the IIT KGP attendance rules?")["results"][0]
    assert result["url"] == HOME_URL + "rules.pdf#page=3"
    assert result["page"] == 3
    assert result["fetched_at"] == FETCHED_AT
    index.update(
        [
            Document(
                HOME_URL + "rules.pdf", "Updated rules", "Registration for courses.", FETCHED_AT
            ),
        ]
    )
    assert index.search("attendance")["status"] == "no_matches"
    assert len(index.search("registration")["results"]) == 1
    assert index.search("library")["status"] == "ok"
    with pytest.raises(ValueError, match="unchanged"):
        index.update([])
    with pytest.raises(ValueError, match="unchanged"):
        index.update([Document(HOME_URL + "rules.pdf", "Empty", "", FETCHED_AT)])
    assert index.search("registration")["status"] == "ok"


def test_search_validation_and_query_syntax(tmp_path):
    index = WebsiteIndex(tmp_path / "knowledge.sqlite3")
    index.update([Document(HOME_URL, "Admissions", "Undergraduate admissions.", FETCHED_AT)])
    for query in ["", " ", "x" * 1001]:
        with pytest.raises(ValueError):
            index.search(query)
    for limit in [0, 11]:
        with pytest.raises(ValueError):
            index.search("admissions", limit)
    assert index.search('admissions" OR * - NOT (')["status"] == "ok"
    assert index.search("what is the")["status"] == "no_matches"
    assert index.search("quantumgeese")["status"] == "no_matches"


def test_crawl_to_index_search(tmp_path):
    requested = []

    def respond(request):
        requested.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        if request.url.path == "/":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    "<title>Institute</title><main>Welcome to the institute.</main>"
                    "<a href='/rules'>Rules</a><a href='/rules#top'>Duplicate</a>"
                    "<a href='/private'>Private</a><a href='/redirect'>Redirect</a>"
                    "<a href='https://evil.example'>Outside</a>"
                ),
            )
        if request.url.path == "/rules":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=("<title>Academic regulations</title><main>Attendance policy details.</main>"),
            )
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "https://evil.example/private"})
        pytest.fail(f"Unexpected network request: {request.url}")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = WebsiteCrawler(client, delay=0).crawl([HOME_URL])
    assert len(result.documents) == 2
    assert len(result.errors) == 2
    assert requested.count(HOME_URL + "rules") == 1
    assert not any("evil.example" in url or url.endswith("/private") for url in requested)

    path = tmp_path / "knowledge.sqlite3"
    WebsiteIndex(path).update(result.documents)
    response = WebsiteIndex(path).search("attendance policy")
    assert response["status"] == "ok"
    assert response["results"][0]["url"] == HOME_URL + "rules"
    assert "Attendance policy" in response["results"][0]["text"]


def test_robots_failure_does_not_fetch_pages():
    requested = []

    def respond(request):
        requested.append(request.url.path)
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = WebsiteCrawler(client, delay=0).crawl([HOME_URL])
    assert not result.documents
    assert result.errors
    assert requested == ["/robots.txt"]


def test_crawl_limits_and_missing_robots():
    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text=("<main>Institute content.</main><a href='/other'>Another page</a>"),
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = WebsiteCrawler(client, delay=0).crawl([HOME_URL], max_pages=1)
        assert result.visited == 1
        assert len(result.documents) == 1
        result = WebsiteCrawler(client, delay=0).crawl([HOME_URL], max_depth=0)
        assert result.visited == 1


def test_oversized_response_is_not_indexed(monkeypatch):
    monkeypatch.setattr(crawler, "MAX_DOWNLOAD_BYTES", 20)

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "text/html"}, text="x" * 21)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = WebsiteCrawler(client, delay=0).crawl([HOME_URL])
    assert not result.documents
    assert "15 MB" in result.errors[0]


async def test_mcp_reports_unavailable_index(tmp_path, monkeypatch):
    path = tmp_path / "knowledge.sqlite3"
    monkeypatch.setattr(settings, "rag_index_path", path)
    assert (await search_iitkgp_website("admissions"))["status"] == "not_indexed"
    assert (await search_iitkgp_website(""))["status"] == "invalid_query"
    WebsiteIndex(path).update(
        [
            Document(HOME_URL, "Admissions", "Undergraduate admissions.", FETCHED_AT),
        ]
    )
    result = await search_iitkgp_website("admissions")
    assert result["status"] == "ok"
    assert result["results"][0]["url"] == HOME_URL
    path.write_text("broken database")
    assert (await search_iitkgp_website("admissions"))["status"] == "unavailable"


def test_pdf_page_provenance():
    pypdf = pytest.importorskip("pypdf")
    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    # A minimal text stream is enough to exercise real PDF extraction.
    stream = pypdf.generic.DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 720 Td (Attendance policy.) Tj ET")
    font = pypdf.generic.DictionaryObject(
        {
            pypdf.generic.NameObject("/Type"): pypdf.generic.NameObject("/Font"),
            pypdf.generic.NameObject("/Subtype"): pypdf.generic.NameObject("/Type1"),
            pypdf.generic.NameObject("/BaseFont"): pypdf.generic.NameObject("/Helvetica"),
        }
    )
    page[pypdf.generic.NameObject("/Resources")] = pypdf.generic.DictionaryObject(
        {
            pypdf.generic.NameObject("/Font"): pypdf.generic.DictionaryObject(
                {
                    pypdf.generic.NameObject("/F1"): writer._add_object(font),
                }
            ),
        }
    )
    page[pypdf.generic.NameObject("/Contents")] = writer._add_object(stream)
    writer.add_metadata({"/Title": "Academic rules"})
    output = BytesIO()
    writer.write(output)
    documents = extract_pdf(output.getvalue(), HOME_URL + "rules.pdf", FETCHED_AT)
    assert documents[0].title == "Academic rules"
    assert documents[0].page == 1
    assert "Attendance policy." in documents[0].text
