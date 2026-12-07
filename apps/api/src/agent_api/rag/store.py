"""Chunk stores with hybrid retrieval (vector similarity + full-text), fused by reciprocal rank.

The access filter is a parameter of the search itself: `max_rank` is the caller's role rank and
the store only ever scores chunks whose audience rank is at or below it. In Postgres the filter
is in the WHERE clause of both the vector and the full-text query, so a chunk above the caller's
role is never read, ranked or returned.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Protocol

from agent_api.rag.chunking import Chunk
from agent_api.security.rbac import Role

RRF_K = 60
_WORD = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class ScoredChunk:
    chunk: Chunk
    score: float


class ChunkStore(Protocol):
    async def upsert(
        self, chunks: list[Chunk], vectors: list[list[float]], *, corpus_version: str
    ) -> None: ...

    async def search(
        self, *, query_text: str, query_vector: list[float], max_rank: int, k: int
    ) -> list[ScoredChunk]: ...


def _terms(text: str) -> list[str]:
    from agent_api.rag.embeddings import _stem

    return [_stem(w) for w in _WORD.findall(text.lower()) if len(w) > 1]


def rrf(rankings: list[list[str]], k: int = RRF_K) -> dict[str, float]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for position, chunk_id in enumerate(ranking):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + position + 1)
    return scores


class InMemoryChunkStore:
    def __init__(self) -> None:
        self._chunks: dict[str, tuple[Chunk, list[float], Counter[str]]] = {}

    async def upsert(self, chunks: list[Chunk], vectors: list[list[float]], *, corpus_version: str) -> None:
        for chunk, vector in zip(chunks, vectors, strict=True):
            self._chunks[chunk.id] = (chunk, vector, Counter(_terms(f"{chunk.title} {chunk.text}")))

    async def search(
        self, *, query_text: str, query_vector: list[float], max_rank: int, k: int
    ) -> list[ScoredChunk]:
        # The role filter comes first: nothing above max_rank is scored.
        visible = [item for item in self._chunks.values() if item[0].audience.rank <= max_rank]
        if not visible:
            return []
        by_vector = sorted(
            visible, key=lambda item: -sum(a * b for a, b in zip(item[1], query_vector, strict=True))
        )
        terms = set(_terms(query_text))
        n = len(visible)
        df = Counter(t for item in visible for t in set(item[2]))

        def bm25(counts: Counter[str]) -> float:
            length = sum(counts.values()) or 1
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if tf:
                    idf = math.log(1 + (n - df[term] + 0.5) / (df[term] + 0.5))
                    score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / 40))
            return score

        keyword = [(item, bm25(item[2])) for item in visible]
        by_keyword = [item for item, score in sorted(keyword, key=lambda x: -x[1]) if score > 0]
        fused = rrf([[i[0].id for i in by_vector[: k * 4]], [i[0].id for i in by_keyword[: k * 4]]])
        ranked = sorted(fused.items(), key=lambda x: -x[1])[:k]
        return [ScoredChunk(self._chunks[cid][0], score) for cid, score in ranked]


SEARCH_SQL = """
WITH vector_hits AS (
    SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s::vector) AS position
    FROM chunks
    WHERE audience_rank <= %(max_rank)s
    ORDER BY embedding <=> %(vector)s::vector
    LIMIT %(pool)s
),
text_hits AS (
    SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, query) DESC) AS position
    FROM chunks, websearch_to_tsquery('english', %(text)s) AS query
    WHERE audience_rank <= %(max_rank)s AND tsv @@ query
    ORDER BY ts_rank_cd(tsv, query) DESC
    LIMIT %(pool)s
),
fused AS (
    SELECT id, sum(1.0 / (%(rrf_k)s + position)) AS score
    FROM (SELECT * FROM vector_hits UNION ALL SELECT * FROM text_hits) AS hits
    GROUP BY id
)
SELECT c.id, c.doc_id, c.title, c.audience, c.text, f.score
FROM fused f JOIN chunks c ON c.id = f.id
WHERE c.audience_rank <= %(max_rank)s
ORDER BY f.score DESC, c.id
LIMIT %(k)s
"""

UPSERT_SQL = """
INSERT INTO chunks (id, doc_id, title, audience, audience_rank, text, embedding, corpus_version)
VALUES (%(id)s, %(doc_id)s, %(title)s, %(audience)s, %(audience_rank)s, %(text)s, %(embedding)s::vector,
        %(corpus_version)s)
ON CONFLICT (id) DO UPDATE SET
    doc_id = EXCLUDED.doc_id, title = EXCLUDED.title, audience = EXCLUDED.audience,
    audience_rank = EXCLUDED.audience_rank, text = EXCLUDED.text, embedding = EXCLUDED.embedding,
    corpus_version = EXCLUDED.corpus_version, updated_at = now()
"""


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{v:.7f}" for v in vector) + "]"


class PgVectorChunkStore:
    """Neon / Postgres with pgvector. Needs the `chunks` table from the migrations."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def upsert(self, chunks: list[Chunk], vectors: list[list[float]], *, corpus_version: str) -> None:
        rows = [
            {
                "id": c.id,
                "doc_id": c.doc_id,
                "title": c.title,
                "audience": c.audience.value,
                "audience_rank": c.audience.rank,
                "text": c.text,
                "embedding": _vector_literal(v),
                "corpus_version": corpus_version,
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(UPSERT_SQL, rows)

    async def search(
        self, *, query_text: str, query_vector: list[float], max_rank: int, k: int
    ) -> list[ScoredChunk]:
        params = {
            "vector": _vector_literal(query_vector),
            "text": query_text,
            "max_rank": max_rank,
            "pool": k * 4,
            "rrf_k": RRF_K,
            "k": k,
        }
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(SEARCH_SQL, params)
            rows = await cur.fetchall()
        return [
            ScoredChunk(
                Chunk(row["id"], row["doc_id"], row["title"], Role(row["audience"]), row["text"]),
                float(row["score"]),
            )
            for row in rows
        ]
