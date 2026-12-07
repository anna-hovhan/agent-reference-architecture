"""Output guard: schema, citations, grounding and PII masking by role, in that order.

1. Schema: the draft must be a `DraftAnswer` (text plus cited chunk ids).
2. Citations: every cited id, in the list or inline as `[chunk-id]`, must be a chunk retrieved in
   this run. Unknown ids are removed, and sentences that relied only on them are dropped.
3. Grounding: each sentence with a citation is checked against the cited chunk text. A lexical
   check runs first; sentences it cannot confirm go to a model judge (structured output). An
   unsupported sentence is removed; if nothing is left, the answer says it could not verify.
4. Masking: PII in the final text is masked for the caller's role (viewer: removed; staff roles:
   partial hints). Placeholders from the user's own input are restored first, then masked.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, Field, ValidationError

from agent_api.gateway.budget import RunMeter
from agent_api.gateway.errors import BudgetExceeded, DeadlineExceeded, GatewayError
from agent_api.gateway.gateway import ModelGateway
from agent_api.gateway.models import GraphRole
from agent_api.guardrails.pii import PiiVault, mask_text
from agent_api.guardrails.untrusted import UNTRUSTED_NOTICE, wrap
from agent_api.security.rbac import Role

logger = logging.getLogger(__name__)

CITATION = re.compile(r"\[([a-z0-9][a-z0-9._:-]*#\d+)\]")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "is",
        "are",
        "be",
        "was",
        "were",
        "it",
        "this",
        "that",
        "by",
        "as",
        "at",
        "from",
        "can",
        "may",
        "will",
        "your",
        "you",
        "our",
        "we",
        "they",
        "their",
        "its",
        "if",
        "not",
        "no",
        "do",
        "does",
        "within",
        "after",
        "before",
        "than",
        "then",
        "there",
        "which",
        "who",
    ]
)

UNVERIFIED = "I could not verify an answer to this from the knowledge base."


class DraftAnswer(BaseModel):
    answer: str = Field(min_length=1, max_length=8_000)
    citations: list[str] = Field(default_factory=list)


class FinalAnswer(BaseModel):
    answer: str
    citations: list[str]
    removed_sentences: int
    verified: bool


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.split(text.strip()) if s.strip()]


def _content_words(text: str) -> set[str]:
    return {w for w in _WORD.findall(CITATION.sub(" ", text.lower())) if w not in _STOP and len(w) > 2}


def lexical_support(sentence: str, evidence: str) -> float:
    words = _content_words(sentence)
    if not words:
        return 1.0
    return len(words & _content_words(evidence)) / len(words)


class ClaimCheck(BaseModel):
    index: int
    supported: bool


class GroundingVerdict(BaseModel):
    claims: list[ClaimCheck]


GROUNDING_SYSTEM = (
    "You check whether each numbered claim is supported by the evidence quoted for it. A claim is "
    "supported only if the evidence states it or directly implies it. Return one verdict per claim."
    "\n\n" + UNTRUSTED_NOTICE
)


@dataclass
class OutputGuard:
    gateway: ModelGateway | None
    lexical_threshold: float = 0.6

    async def check(
        self,
        draft: object,
        *,
        evidence: Mapping[str, str],
        role: Role,
        vault: PiiVault | None,
        meter: RunMeter,
    ) -> FinalAnswer:
        try:
            parsed = draft if isinstance(draft, DraftAnswer) else DraftAnswer.model_validate(draft)
        except ValidationError:
            logger.info("output_schema_invalid")
            return FinalAnswer(answer=UNVERIFIED, citations=[], removed_sentences=0, verified=False)

        kept: list[str] = []
        removed = 0
        to_judge: list[tuple[int, str, list[str]]] = []
        for sentence in sentences(parsed.answer):
            cited = CITATION.findall(sentence)
            if not cited:
                kept.append(sentence)  # connective text; masked below, carries no claim id
                continue
            known = [c for c in cited if c in evidence]
            if not known:
                removed += 1
                continue
            clean = CITATION.sub(lambda m: m.group() if m.group(1) in evidence else "", sentence).strip()
            support = max(lexical_support(clean, evidence[c]) for c in known)
            kept.append(clean)
            if support < self.lexical_threshold:
                to_judge.append((len(kept) - 1, clean, known))

        if to_judge:
            unsupported = await self._judge(to_judge, evidence, meter)
            for index in sorted(unsupported, reverse=True):
                del kept[index]
                removed += 1

        cited_ids = sorted({c for s in kept for c in CITATION.findall(s)})
        has_claims = bool(cited_ids)
        text = " ".join(kept).strip()
        if not has_claims:
            text, cited_ids = UNVERIFIED, []
        if vault is not None:
            text = vault.restore(text)
        text = mask_text(text, level="full" if role is Role.VIEWER else "partial")
        logger.info("output_verdict", extra={"removed_sentences": removed, "citations": len(cited_ids)})
        return FinalAnswer(answer=text, citations=cited_ids, removed_sentences=removed, verified=has_claims)

    async def _judge(
        self, claims: list[tuple[int, str, list[str]]], evidence: Mapping[str, str], meter: RunMeter
    ) -> set[int]:
        """Indexes (into the kept list) of claims the judge did not support."""
        all_indexes = {index for index, _, _ in claims}
        if self.gateway is None:
            return all_indexes
        parts = []
        for n, (_, claim, cited) in enumerate(claims):
            # The judge needs the facts, not the personal data: both sides go masked.
            quoted = "\n".join(wrap("document", mask_text(evidence[c], level="full"), ref=c) for c in cited)
            masked_claim = mask_text(claim, level="full")
            parts.append(f"Claim {n}: {wrap('draft', masked_claim)}\nEvidence for claim {n}:\n{quoted}")
        try:
            parsed = await self.gateway.parse(
                GraphRole.GROUNDING,
                GroundingVerdict,
                meter=meter,
                system=GROUNDING_SYSTEM,
                messages=[{"role": "user", "content": "\n\n".join(parts)}],
            )
        except (BudgetExceeded, DeadlineExceeded):
            raise
        except GatewayError:
            return all_indexes  # fail closed: unverifiable claims are removed
        supported = {c.index for c in parsed.output.claims if c.supported}
        return {index for n, (index, _, _) in enumerate(claims) if n not in supported}
