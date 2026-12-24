"""Turn text into vectors, so that "paisa wapas kab milega" can find the article about refunds.

Two embedders share one interface:

* ``OpenAICompatEmbedder`` calls an embedding service that speaks the OpenAI format. It is set
  up for Google's free Gemini embeddings.
* ``LocalHashEmbedder`` runs in this process with no key and no network. It hashes words and
  letter groups into a vector, so it matches on shared words more than on meaning. Tests, CI and
  a keyless demo use it, and it is a fine fallback, but it is not as smart as a real model.

Both return vectors of the same size, normalised to length 1, so a dot product is the cosine.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from typing import Protocol

import httpx

from sahayak.core.config import Settings
from sahayak.core.errors import AppError
from sahayak.db.vector import EMBEDDING_DIM
from sahayak.knowledge.text import terms

GOOGLE_EMBEDDINGS_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
BATCH_SIZE = 16


class EmbeddingUnavailable(AppError):
    status_code = 503

    def __init__(self, message: str, *, code: str = "embedding_unavailable"):
        super().__init__(message, code=code)


class Embedder(Protocol):
    name: str  # saved with every vector: vectors from different embedders cannot be compared
    # A vector this similar to the question counts as an answer even with no word in common.
    min_similarity: float

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def normalise(vector: list[float]) -> list[float]:
    length = math.sqrt(sum(v * v for v in vector))
    return [v / length for v in vector] if length else vector


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class LocalHashEmbedder:
    name = f"local-hash-v2:{EMBEDDING_DIM}"
    min_similarity = 0.30

    @staticmethod
    def _slot(feature: str) -> tuple[int, float]:
        digest = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
        return digest % EMBEDDING_DIM, 1.0 if (digest >> 40) & 1 else -1.0

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * EMBEDDING_DIM
        words = terms(text)
        features: list[tuple[str, float]] = [(f"w:{w}", 1.0) for w in words]
        features += [(f"b:{a} {b}", 0.6) for a, b in zip(words, words[1:], strict=False)]
        for word in words:
            padded = f"#{word}#"
            if len(word) >= 4:  # letter groups let "wapas" meet "vapas" and "refund" meet "refunds"
                features += [(f"c:{padded[i : i + 3]}", 0.25) for i in range(len(padded) - 2)]
        for feature, weight in features:
            slot, sign = self._slot(feature)
            vector[slot] += sign * weight
        return normalise(vector)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class OpenAICompatEmbedder:
    min_similarity = 0.68

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        http: httpx.AsyncClient,
        label: str = "google",
        timeout: float = 30.0,
    ) -> None:
        self.name = f"{label}:{model}:{EMBEDDING_DIM}"
        self._url = base_url.rstrip("/") + "/embeddings"
        self._model = model
        self._key = api_key
        self._http = http
        self._timeout = timeout

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), BATCH_SIZE):
            vectors += await self._batch(texts[start : start + BATCH_SIZE])
        return vectors

    async def _batch(self, batch: list[str], *, retried: bool = False) -> list[list[float]]:
        try:
            response = await self._http.post(
                self._url,
                json={"model": self._model, "input": batch},
                headers={"Authorization": f"Bearer {self._key}"},
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise EmbeddingUnavailable(
                f"The embedding service could not be reached ({type(exc).__name__})"
            ) from exc
        if response.status_code == 429 and not retried:
            await asyncio.sleep(min(float(response.headers.get("retry-after", 2) or 2), 5.0))
            return await self._batch(batch, retried=True)
        if response.status_code != 200:
            # Never echo the body: it can repeat the request, and the request carries a key.
            raise EmbeddingUnavailable(
                f"The embedding service answered {response.status_code}. "
                "Check the key and the model name."
                if response.status_code in (400, 401, 403, 404)
                else f"The embedding service answered {response.status_code}. Try again soon."
            )
        try:
            rows = sorted(response.json()["data"], key=lambda r: r["index"])
            raw = [[float(x) for x in r["embedding"]] for r in rows]
        except (KeyError, TypeError, ValueError) as exc:
            raise EmbeddingUnavailable(
                "The embedding service sent an answer I cannot read"
            ) from exc
        if len(raw) != len(batch) or any(len(v) < EMBEDDING_DIM for v in raw):
            raise EmbeddingUnavailable(
                f"The embedding model must return at least {EMBEDDING_DIM} numbers per text"
            )
        # Gemini embeddings can be cut short without losing their meaning. Keep the first
        # EMBEDDING_DIM numbers and rescale to length 1.
        return [normalise(v[:EMBEDDING_DIM]) for v in raw]


def build_embedder(settings: Settings, http: httpx.AsyncClient) -> Embedder:
    provider = settings.embeddings_provider
    key = settings.google_api_key
    if provider == "local" or (provider == "auto" and key is None):
        return LocalHashEmbedder()
    if key is None:
        raise ValueError("SAHAYAK_EMBEDDINGS_PROVIDER=google needs SAHAYAK_GOOGLE_API_KEY")
    return OpenAICompatEmbedder(
        base_url=GOOGLE_EMBEDDINGS_URL,
        api_key=key.get_secret_value(),
        model=settings.embedding_model,
        http=http,
    )
