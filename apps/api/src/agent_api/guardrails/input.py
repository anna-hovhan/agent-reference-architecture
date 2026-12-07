"""Input guard, the first graph node: validate, normalize, redact PII, screen for injection.

Only the redacted text leaves this module. The verdict records what was found (kinds and counts,
never values), so it is safe for the state, logs and the audit log.
"""

from __future__ import annotations

import logging

from pydantic import BaseModel

from agent_api.gateway.budget import RunMeter
from agent_api.guardrails.injection import InjectionScreen, normalize
from agent_api.guardrails.pii import PiiVault, redact

logger = logging.getLogger(__name__)

MAX_QUESTION_CHARS = 4_000


class InputVerdict(BaseModel):
    allowed: bool
    redacted_text: str
    pii_kinds: dict[str, int]
    categories: list[str]
    reason: str | None = None
    screened_by: str


class InputGuard:
    def __init__(self, screen: InjectionScreen, *, max_chars: int = MAX_QUESTION_CHARS) -> None:
        self._screen = screen
        self._max_chars = max_chars

    async def check(self, text: str, *, vault: PiiVault, meter: RunMeter) -> InputVerdict:
        normalized = normalize(text)
        if not normalized:
            return InputVerdict(
                allowed=False,
                redacted_text="",
                pii_kinds={},
                categories=[],
                reason="empty",
                screened_by="validation",
            )
        if len(normalized) > self._max_chars:
            return InputVerdict(
                allowed=False,
                redacted_text="",
                pii_kinds={},
                categories=[],
                reason="too_long",
                screened_by="validation",
            )
        redaction = redact(normalized, vault)
        # The classifier sees redacted text only: no raw PII is sent to a model for screening.
        result = (await self._screen.screen({"input": redaction.text}, kind="user_input", meter=meter))[
            "input"
        ]
        verdict = InputVerdict(
            allowed=not result.blocked,
            redacted_text=redaction.text,
            pii_kinds=redaction.kinds,
            categories=result.categories,
            reason=("injection:" + ",".join(result.categories)) if result.blocked else None,
            screened_by=result.source,
        )
        logger.info(
            "input_verdict",
            extra={
                "allowed": verdict.allowed,
                "categories": verdict.categories,
                "pii_kinds": verdict.pii_kinds,
                "screened_by": verdict.screened_by,
            },
        )
        return verdict


def _rejected(reason: str) -> InputVerdict:
    return InputVerdict(
        allowed=False, redacted_text="", pii_kinds={}, categories=[], reason=reason, screened_by="validation"
    )
