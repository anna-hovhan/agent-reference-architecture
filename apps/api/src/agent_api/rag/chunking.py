"""Split documents into chunks. Policies are short, so a chunk is a paragraph, and long
paragraphs are split at sentence boundaries. Chunk ids are `<doc id>#<n>`, the form citations use."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_api.domain.corpus import Document
from agent_api.security.rbac import Role

_SENTENCE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    doc_id: str
    title: str
    audience: Role
    text: str


def chunk_document(doc: Document, *, max_chars: int = 700) -> list[Chunk]:
    pieces: list[str] = []
    for paragraph in (p.strip() for p in doc["text"].split("\n\n")):
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            pieces.append(paragraph)
            continue
        current = ""
        for sentence in _SENTENCE.split(paragraph):
            if current and len(current) + len(sentence) + 1 > max_chars:
                pieces.append(current)
                current = sentence
            else:
                current = f"{current} {sentence}".strip()
        if current:
            pieces.append(current)
    audience = Role(doc["audience"])
    return [
        Chunk(f"{doc['id']}#{n}", doc["id"], doc["title"], audience, text) for n, text in enumerate(pieces)
    ]
