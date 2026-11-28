"""Embeddings as LangChain `Embeddings` implementations.

GeminiEmbeddings calls the Gemini REST API in batches with a reduced output
dimension (vectors are L2-normalised, as Google recommends for truncated
dimensions). HashingEmbeddings is a deterministic, offline fallback (lexical
feature hashing) so development and tests work without any API key.
"""
from __future__ import annotations

import contextlib
import contextvars
import math
import zlib
import re
import time
from typing import List

import httpx
from langchain_core.embeddings import Embeddings

from app.core.config import settings

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"


# Inside a chat request a user is waiting: retry rate limits briefly, then let the caller
# degrade (skip indexing / answer without retrieval). Background ingestion retries longer.
_INTERACTIVE = contextvars.ContextVar("embeddings_interactive", default=False)


@contextlib.contextmanager
def interactive():
    token = _INTERACTIVE.set(True)
    try:
        yield
    finally:
        _INTERACTIVE.reset(token)


def _normalise(v: List[float]) -> List[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


class GeminiEmbeddings(Embeddings):
    def __init__(self, api_key: str, model: str, dimension: int, batch_size: int = 64):
        self.api_key, self.model, self.dimension, self.batch_size = api_key, model, dimension, batch_size

    def _embed(self, texts: List[str], task: str) -> List[List[float]]:
        out: List[List[float]] = []
        with httpx.Client(timeout=60) as client:
            for i in range(0, len(texts), self.batch_size):
                batch = texts[i:i + self.batch_size]
                body = {"requests": [{
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": t[:8000]}]},
                    "taskType": task,
                    "outputDimensionality": self.dimension,
                } for t in batch]}
                out += [_normalise(e["values"]) for e in self._post(client, body)["embeddings"]]
        return out

    def _post(self, client: httpx.Client, body: dict, attempts: int = 6) -> dict:
        """POST with exponential backoff on rate limits (429), server errors and timeouts."""
        delay = 2.0
        if _INTERACTIVE.get():
            attempts = min(attempts, 2)
        for attempt in range(attempts):
            try:
                # key in a header, never in the URL (URLs end up in logs and proxies)
                r = client.post(GEMINI_URL.format(model=self.model), headers={"x-goog-api-key": self.api_key}, json=body)
            except (httpx.TimeoutException, httpx.TransportError):
                r = None
            if r is not None and r.status_code < 400:
                return r.json()
            retryable = r is None or r.status_code == 429 or r.status_code >= 500
            if not retryable or attempt == attempts - 1:
                raise RuntimeError(f"Gemini embeddings failed ({'HTTP ' + str(r.status_code) if r is not None else 'network error'})")
            wait = float(r.headers.get("retry-after", delay)) if r is not None else delay
            time.sleep(min(wait, 5 if _INTERACTIVE.get() else 60))
            delay = min(delay * 2, 60)
        raise RuntimeError("unreachable")

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT") if texts else []

    def embed_query(self, text: str) -> List[float]:
        return self._embed([text], "RETRIEVAL_QUERY")[0]


class HashingEmbeddings(Embeddings):
    def __init__(self, dimension: int):
        self.dimension = dimension

    def _vec(self, text: str) -> List[float]:
        # crc32 is implemented in C and stable across processes (unlike hash()), ~10x faster than md5
        v = [0.0] * self.dimension
        words = re.findall(r"[a-z0-9]+", text.lower())
        dim = self.dimension
        for token in words + [a + "_" + b for a, b in zip(words, words[1:])]:
            h = zlib.crc32(token.encode())
            v[h % dim] += 1.0 if (h >> 16) & 1 else -1.0
        return _normalise(v)

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._vec(text)


def get_embeddings() -> Embeddings:
    if settings.google_api_key:
        return GeminiEmbeddings(settings.google_api_key, settings.embedding_model, settings.embedding_dimension)
    return HashingEmbeddings(settings.embedding_dimension)


def embeddings_provider() -> str:
    return f"gemini:{settings.embedding_model}" if settings.google_api_key else "local-hashing (no GOOGLE_API_KEY)"
