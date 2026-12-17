"""Embedding client for Gemini's native API with bounded retries and validation."""

import logging
import math
import time

import httpx

from kgp_student_assistant.core.config import settings

logger = logging.getLogger(__name__)


class EmbeddingClient:
    """Request vectors without logging input text, API keys, or embedding values."""

    def __init__(
        self,
        client: httpx.Client,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        dimensions: int | None = None,
        max_retries: int | None = None,
        retry_base_seconds: float | None = None,
    ) -> None:
        self.client = client
        secret = settings.embedding_api_key
        self.api_key = api_key or (secret.get_secret_value() if secret else "")
        self.base_url = (base_url or settings.embedding_base_url).rstrip("/")
        self.model = model or settings.embedding_model
        self.dimensions = dimensions or settings.embedding_dimensions
        self.max_retries = max_retries or settings.embedding_max_retries
        self.retry_base_seconds = retry_base_seconds or settings.embedding_retry_base_seconds
        if settings.embedding_provider != "gemini":
            raise ValueError("EMBEDDING_PROVIDER must be 'gemini'.")
        if not self.api_key:
            raise ValueError("EMBEDDING_API_KEY is required to create embeddings.")
        if self.dimensions < 1:
            raise ValueError("EMBEDDING_DIMENSIONS must be a positive integer.")

    def embed_texts(
        self,
        texts: list[str],
        *,
        input_type: str = "query",
    ) -> list[list[float]]:
        """Embed queries or documents, preserving input order."""
        if not texts:
            return []
        if any(not text.strip() for text in texts):
            raise ValueError("Embedding input cannot contain blank text.")
        if input_type not in {"query", "document"}:
            raise ValueError("input_type must be 'query' or 'document'.")

        if input_type == "query":
            prepared_texts = [f"task: search result | query: {text}" for text in texts]
        else:
            prepared_texts = [f"title: none | text: {text}" for text in texts]

        model_name = self.model.removeprefix("models/")
        requests = [
            {
                "model": f"models/{model_name}",
                "content": {"parts": [{"text": text}]},
                "outputDimensionality": self.dimensions,
            }
            for text in prepared_texts
        ]

        response: httpx.Response | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.client.post(
                    f"{self.base_url}/models/{model_name}:batchEmbedContents",
                    headers={"x-goog-api-key": self.api_key},
                    json={"requests": requests},
                )
                if response.status_code == 429 or response.status_code >= 500:
                    response.raise_for_status()
                response.raise_for_status()
                break
            except httpx.HTTPStatusError as exc:
                if attempt >= self.max_retries or exc.response.status_code < 500 and exc.response.status_code != 429:
                    raise RuntimeError(
                        f"Embedding service returned HTTP {exc.response.status_code}."
                    ) from exc
                self._wait(attempt, exc.response)
            except httpx.RequestError as exc:
                if attempt >= self.max_retries:
                    raise RuntimeError("Could not reach the embedding service.") from exc
                self._wait(attempt)

        if response is None:
            raise RuntimeError("Embedding request did not produce a response.")
        try:
            items = response.json()["embeddings"]
            vectors = [item["values"] for item in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("Embedding service returned an invalid response.") from exc
        if len(vectors) != len(texts):
            raise RuntimeError("Embedding service returned the wrong number of vectors.")
        for vector in vectors:
            if len(vector) != self.dimensions or not all(
                isinstance(value, (int, float)) and math.isfinite(value) for value in vector
            ):
                raise RuntimeError("Embedding service returned a vector with invalid dimensions or values.")
        return [[float(value) for value in vector] for vector in vectors]

    def _wait(self, attempt: int, response: httpx.Response | None = None) -> None:
        seconds = self.retry_base_seconds * (2**attempt)
        retry_after = response.headers.get("Retry-After") if response is not None else None
        if retry_after:
            try:
                seconds = max(seconds, float(retry_after))
            except ValueError:
                pass
        logger.warning(
            "Embedding request failed; retrying",
            extra={"attempt": attempt + 1, "delay_seconds": seconds},
        )
        time.sleep(seconds)


def embedding_model_id() -> str:
    """Identify model and dimensionality so stale vectors are re-embedded."""
    return (
        f"{settings.embedding_provider}:{settings.embedding_model}:"
        f"{settings.embedding_dimensions}"
    )
