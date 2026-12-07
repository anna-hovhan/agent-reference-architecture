from __future__ import annotations

import hashlib
from dataclasses import dataclass

from agent_api.domain.corpus import DOCUMENTS, Document
from agent_api.rag.chunking import Chunk, chunk_document
from agent_api.rag.embeddings import Embeddings
from agent_api.rag.store import ChunkStore
from agent_api.security.rbac import Role


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    id: str
    doc_id: str
    title: str
    text: str
    score: float


def corpus_version(documents: list[Document]) -> str:
    digest = hashlib.sha256()
    for doc in sorted(documents, key=lambda d: d["id"]):
        digest.update(f"{doc['id']}\x1f{doc['audience']}\x1f{doc['title']}\x1f{doc['text']}\x1e".encode())
    return digest.hexdigest()[:12]


class Retriever:
    def __init__(self, embeddings: Embeddings, store: ChunkStore) -> None:
        self._embeddings = embeddings
        self._store = store

    @property
    def store(self) -> ChunkStore:
        return self._store

    async def ingest(self, documents: list[Document] = DOCUMENTS) -> str:
        chunks: list[Chunk] = [c for doc in documents for c in chunk_document(doc)]
        vectors = await self._embeddings.embed([f"{c.title}. {c.text}" for c in chunks])
        version = corpus_version(documents)
        await self._store.upsert(chunks, vectors, corpus_version=version)
        return version

    async def search(self, query: str, *, role: Role, k: int = 4) -> list[RetrievedChunk]:
        """`role` is required: there is no unfiltered search."""
        [vector] = await self._embeddings.embed([query])
        hits = await self._store.search(query_text=query, query_vector=vector, max_rank=role.rank, k=k)
        return [
            RetrievedChunk(h.chunk.id, h.chunk.doc_id, h.chunk.title, h.chunk.text, h.score) for h in hits
        ]
