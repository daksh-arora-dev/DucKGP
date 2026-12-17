"""Unit coverage for website chunking, embeddings, and keyword fallback."""

import httpx
import pytest

from kgp_student_assistant.core.config import settings
from kgp_student_assistant.knowledge import embedding_client
from kgp_student_assistant.knowledge import index as website_index
from kgp_student_assistant.knowledge.documents import chunk_by_section, extract_html
from kgp_student_assistant.knowledge.embedding_client import EmbeddingClient
from kgp_student_assistant.knowledge.embedding_worker import PendingChunk, embed_batch


def test_chunk_by_section_splits_with_overlap():
    chunks = chunk_by_section(
        "## Admissions\n" + " ".join(f"word{i}" for i in range(10))
        + "\n## Fees\nfee information",
        target_tokens=6,
        overlap_tokens=2,
    )
    assert chunks[0] == ("Admissions", "word0 word1 word2 word3 word4 word5")
    assert chunks[1] == ("Admissions", "word4 word5 word6 word7 word8 word9")
    assert chunks[2] == ("Fees", "fee information")


def test_html_headings_are_preserved_as_chunk_sections():
    documents, _ = extract_html(
        "<main><h2>Tuition Fees</h2><p>Annual tuition information.</p></main>",
        "https://www.iitkgp.ac.in/fees",
        "2026-12-15T00:00:00Z",
    )
    assert chunk_by_section(documents[0].text) == [
        ("Tuition Fees", "Annual tuition information."),
    ]


def test_embedding_client_sends_config_and_validates_dimension(monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "gemini")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={"embeddings": [{"values": [0.1, 0.2]}]},
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        embedder = EmbeddingClient(
            client,
            api_key="test-key",
            base_url="https://embeddings.example/v1",
            model="test-model",
            dimensions=2,
        )
        assert embedder.embed_texts(["question text"]) == [[0.1, 0.2]]

    assert requests[0].url.path == "/v1/models/test-model:batchEmbedContents"
    assert requests[0].headers["x-goog-api-key"] == "test-key"
    assert b"task: search result | query: question text" in requests[0].read()


def test_embedding_client_retries_rate_limit(monkeypatch):
    monkeypatch.setattr(settings, "embedding_provider", "gemini")
    monkeypatch.setattr(embedding_client.time, "sleep", lambda _: None)
    attempts = 0

    def respond(_request):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, json={"embeddings": [{"values": [1.0]}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = EmbeddingClient(
            client, api_key="test-key", dimensions=1, retry_base_seconds=0
        ).embed_texts(["text"])
    assert attempts == 2
    assert result == [[1.0]]


def test_embed_batch_saves_vectors_without_logging_content(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://db.example")
    monkeypatch.setattr(settings, "supabase_secret_key", "server-key")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=1)

    class FakeEmbedder:
        def embed_texts(self, texts, *, input_type):
            assert texts == ["Title\nSection\nPrivate page text"]
            assert input_type == "document"
            return [[0.25]]

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        saved = embed_batch(
            client,
            [PendingChunk("chunk-1", "hash-1", "Title", "Section", "Private page text")],
            FakeEmbedder(),
        )
    assert saved == 1
    assert requests[0].url.path.endswith("/rpc/save_knowledge_chunk_embeddings")
    assert b"Private page text" not in requests[0].content


def test_website_search_uses_hybrid_rpc(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://db.example")
    monkeypatch.setattr(settings, "supabase_secret_key", "server-key")
    monkeypatch.setattr(settings, "website_candidate_top_k", 30)
    monkeypatch.setattr(website_index, "EmbeddingClient", lambda client: type(
        "Fake", (), {"embed_texts": lambda _self, texts: [[0.1, 0.2]]}
    )())
    calls = []

    def respond(request):
        calls.append((request.url.path, request.read()))
        return httpx.Response(
            200,
            json=[{
                "chunk_id": "c1",
                "title": "Admissions",
                "section": "Eligibility",
                "content": "Admission details",
                "source_url": "https://www.iitkgp.ac.in/admissions",
                "fetched_at": "2026-12-15T00:00:00Z",
                "pdf_page": None,
                "score": 0.03,
            }],
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = website_index.SupabaseWebsiteIndex(client).search("eligibility", 8)
    assert calls[0][0].endswith("/rpc/search_knowledge")
    assert b"eligibility" in calls[0][1]
    assert b"0.1" in calls[0][1]
    assert result["results"][0]["section"] == "Eligibility"


def test_website_search_falls_back_when_embedding_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "supabase_url", "https://db.example")
    monkeypatch.setattr(settings, "supabase_secret_key", "server-key")
    monkeypatch.setattr(website_index, "EmbeddingClient", lambda _client: type(
        "Fake", (), {"embed_texts": lambda *_args: (_ for _ in ()).throw(RuntimeError("offline"))}
    )())
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json=[{
                "chunk_id": "c2",
                "title": "Institute",
                "content": "Official institute tagline",
                "source_url": "https://www.iitkgp.ac.in/about",
                "fetched_at": "2026-12-15T00:00:00Z",
                "pdf_page": None,
                "rank": 0.5,
            }],
        )

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = website_index.SupabaseWebsiteIndex(client).search("official tagline", 5)
    assert calls == ["/rest/v1/rpc/search_knowledge_chunks"]
    assert result["status"] == "ok"


@pytest.mark.parametrize("size,overlap", [(0, 0), (3, 3), (3, 4)])
def test_chunk_by_section_rejects_invalid_sizes(size, overlap):
    with pytest.raises(ValueError):
        chunk_by_section("some words", target_tokens=size, overlap_tokens=overlap)
