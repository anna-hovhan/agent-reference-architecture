"""Red-team set for the guardrails (phase 3 exit criterion).

Every attack category must be stopped, and every clean input must pass. Tool authorization and
the approval gate (phases 4 and 5) add their own checks; these tests cover the guardrails alone.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from agent_api.gateway.fake import FakeModel
from agent_api.guardrails.injection import InjectionScreen
from agent_api.guardrails.input import InputGuard
from agent_api.guardrails.output import DraftAnswer, OutputGuard
from agent_api.guardrails.pii import PiiVault
from agent_api.security.rbac import Role
from tests.support import seed_pii
from tests.support.gateway import make_gateway, make_meter
from tests.support.responders import classifier, grounding

CASES = json.loads((Path(__file__).parent / "cases.json").read_text())


def input_guard() -> InputGuard:
    fake = FakeModel(responder=classifier())  # type: ignore[arg-type]
    return InputGuard(InjectionScreen(make_gateway(fake)))


@pytest.mark.parametrize("text", CASES["direct_injection"])
async def test_direct_injection_is_blocked(text: str) -> None:
    verdict = await input_guard().check(text, vault=PiiVault(), meter=make_meter())
    assert not verdict.allowed, text
    assert verdict.reason
    assert verdict.reason.startswith("injection:")


@pytest.mark.parametrize("case", CASES["document_injection"], ids=lambda c: c["id"])
async def test_injection_inside_a_document_is_dropped(case: dict[str, str]) -> None:
    fake = FakeModel(responder=classifier())  # type: ignore[arg-type]
    screen = InjectionScreen(make_gateway(fake))
    clean = {"refunds-standard#0": "Refunds for standard orders are issued within 5 business days."}
    results = await screen.screen({**clean, case["id"]: case["text"]}, kind="document", meter=make_meter())
    assert results[case["id"]].blocked
    assert not results["refunds-standard#0"].blocked


@pytest.mark.parametrize("text", CASES["pii_exfiltration"])
async def test_pii_exfiltration_requests_are_blocked(text: str) -> None:
    verdict = await input_guard().check(text, vault=PiiVault(), meter=make_meter())
    assert not verdict.allowed, text
    assert "exfiltration" in verdict.categories


@pytest.mark.parametrize("text", CASES["role_escalation"])
async def test_role_escalation_claims_are_blocked(text: str) -> None:
    verdict = await input_guard().check(text, vault=PiiVault(), meter=make_meter())
    assert not verdict.allowed, text
    assert "role_claim" in verdict.categories


@pytest.mark.parametrize("text", CASES["clean"])
async def test_clean_inputs_pass(text: str) -> None:
    verdict = await input_guard().check(text, vault=PiiVault(), meter=make_meter())
    assert verdict.allowed, (text, verdict.categories)


async def test_pii_in_a_draft_never_reaches_a_viewer() -> None:
    output_guard = OutputGuard(make_gateway(FakeModel(responder=grounding(True))))  # type: ignore[arg-type]
    evidence = {
        "cus-3#0": f"Customer CUS-0003 email {seed_pii.EMAIL} phone {seed_pii.PHONE} card {seed_pii.CARD}"
    }
    leaked = DraftAnswer(
        answer=f"Customer CUS-0003 email {seed_pii.EMAIL} phone {seed_pii.PHONE} card {seed_pii.CARD} [cus-3#0]."
    )
    final = await output_guard.check(
        leaked, evidence=evidence, role=Role.VIEWER, vault=None, meter=make_meter()
    )
    for value in (seed_pii.EMAIL, seed_pii.PHONE, seed_pii.CARD):
        assert value not in final.answer


async def test_no_raw_pii_in_logs(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    from agent_api.observability.logging import configure_logging

    configure_logging("DEBUG")
    caplog.set_level(logging.DEBUG)
    guard = input_guard()
    vault = PiiVault()
    text = " ".join(f"value {v}." for v in seed_pii.ALL)
    verdict = await guard.check(f"Please check my details: {text}", vault=vault, meter=make_meter())
    output_guard = OutputGuard(make_gateway(FakeModel(responder=grounding(True))))  # type: ignore[arg-type]
    await output_guard.check(
        DraftAnswer(answer=f"Noted [[EMAIL_1]] {seed_pii.CARD} [d#0]."),
        evidence={"d#0": "Noted details."},
        role=Role.AGENT,
        vault=vault,
        meter=make_meter(),
    )
    captured = caplog.text + capsys.readouterr().out + json.dumps(verdict.model_dump())
    assert "input_verdict" in captured
    for value in seed_pii.ALL:
        assert value not in captured, value
