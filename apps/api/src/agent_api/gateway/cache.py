"""Response cache for the direct path (simple questions answered from the knowledge base).

The key is a hash of the normalized question, the caller's role and the corpus version, so a
viewer never receives an answer built for an agent, and a corpus update invalidates old answers.
Only the redacted question is ever used: raw input never reaches the key or the value.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from pydantic import BaseModel

from agent_api.storage.kv import KeyValueStore

_SPACE = re.compile(r"\s+")
_EDGE_PUNCTUATION = re.compile(r"^[\s\W_]+|[\s\W_]+$")


def normalize_question(question: str) -> str:
    text = unicodedata.normalize("NFKC", question).casefold()
    text = _SPACE.sub(" ", text)
    return _EDGE_PUNCTUATION.sub("", text)


class CachedAnswer(BaseModel):
    answer: str
    citations: list[str]
    model: str


class ResponseCache:
    def __init__(self, kv: KeyValueStore, *, ttl_seconds: int, corpus_version: str) -> None:
        self._kv = kv
        self._ttl = ttl_seconds
        self._corpus_version = corpus_version

    def key(self, question: str, role: str) -> str:
        material = "\x1f".join((self._corpus_version, role, normalize_question(question)))
        return "answer:" + hashlib.sha256(material.encode()).hexdigest()

    async def get(self, question: str, role: str) -> CachedAnswer | None:
        raw = await self._kv.get(self.key(question, role))
        if raw is None:
            return None
        try:
            return CachedAnswer.model_validate_json(raw)
        except ValueError:
            await self._kv.delete(self.key(question, role))
            return None

    async def put(self, question: str, role: str, answer: CachedAnswer) -> None:
        await self._kv.set(self.key(question, role), answer.model_dump_json(), ttl_seconds=self._ttl)
