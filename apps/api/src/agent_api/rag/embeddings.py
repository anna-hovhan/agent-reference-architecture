"""Embeddings: AI Gateway in production, a deterministic local model in tests and offline runs.

`HashEmbeddings` is feature hashing over word unigrams and bigrams (with light stemming). It is
not semantic, but it is deterministic, free, and good enough to test retrieval plumbing and the
access filter. Both produce L2-normalized vectors of `dimensions` floats.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from collections.abc import Callable, Sequence
from typing import Protocol

import httpx

_WORD = re.compile(r"[a-z0-9]+")


class Embeddings(Protocol):
    dimensions: int

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector] if norm else vector


class HashEmbeddings:
    def __init__(self, dimensions: int = 512) -> None:
        self.dimensions = dimensions

    def _vector(self, text: str) -> list[float]:
        words = [_stem(w) for w in _WORD.findall(text.lower())]
        features = words + [f"{a} {b}" for a, b in itertools.pairwise(words)]
        vector = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.blake2b(feature.encode(), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (0.5 if " " in feature else 1.0)
        return _normalize(vector)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]


class GatewayEmbeddings:
    """OpenAI-compatible embeddings endpoint of AI Gateway (`/v1/embeddings`)."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        dimensions: int,
        credential: Callable[[], str | None],
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.dimensions = dimensions
        self._model = model
        self._credential = credential
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout_seconds, transport=transport
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        token = self._credential()
        if not token:
            raise RuntimeError("No AI Gateway credential for embeddings")
        response = await self._client.post(
            "/v1/embeddings",
            json={"model": self._model, "input": list(texts), "dimensions": self.dimensions},
            headers={"Authorization": f"Bearer {token}"},
        )
        response.raise_for_status()
        data = sorted(response.json()["data"], key=lambda item: item["index"])
        return [_normalize([float(x) for x in item["embedding"]]) for item in data]

    async def aclose(self) -> None:
        await self._client.aclose()
