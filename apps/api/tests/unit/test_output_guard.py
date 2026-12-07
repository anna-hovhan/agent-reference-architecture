from __future__ import annotations

from agent_api.gateway.fake import FakeModel
from agent_api.guardrails.output import UNVERIFIED, DraftAnswer, OutputGuard, lexical_support
from agent_api.guardrails.pii import PiiVault, redact
from agent_api.security.rbac import Role
from tests.support import seed_pii
from tests.support.gateway import make_gateway, make_meter
from tests.support.responders import grounding

EVIDENCE = {
    "refunds-standard#0": "Refunds for standard orders are issued within 5 business days after the return is received.",
    "refunds-damaged#0": "Damaged items can be refunded without a return if the customer sends a photo.",
}


def guard(supported: bool = True) -> tuple[OutputGuard, FakeModel]:
    fake = FakeModel(responder=grounding(supported))  # type: ignore[arg-type]
    return OutputGuard(make_gateway(fake)), fake


async def test_grounded_answer_passes() -> None:
    output_guard, fake = guard()
    draft = DraftAnswer(
        answer="Refunds for standard orders are issued within 5 business days [refunds-standard#0].",
        citations=["refunds-standard#0"],
    )
    final = await output_guard.check(
        draft, evidence=EVIDENCE, role=Role.VIEWER, vault=None, meter=make_meter()
    )
    assert final.verified
    assert final.citations == ["refunds-standard#0"]
    assert final.removed_sentences == 0
    assert fake.requests == []  # lexical support was enough


async def test_unknown_citation_is_removed() -> None:
    output_guard, _ = guard()
    draft = {
        "answer": "Refunds take 5 business days [refunds-standard#0]. Gold members get double [loyalty-gold#3].",
        "citations": ["refunds-standard#0", "loyalty-gold#3"],
    }
    final = await output_guard.check(
        draft, evidence=EVIDENCE, role=Role.AGENT, vault=None, meter=make_meter()
    )
    assert "Gold members" not in final.answer
    assert final.citations == ["refunds-standard#0"]
    assert final.removed_sentences == 1


async def test_unsupported_claim_goes_to_the_judge_and_is_removed() -> None:
    output_guard, fake = guard(supported=False)
    draft = DraftAnswer(
        answer=(
            "Refunds are issued within 5 business days [refunds-standard#0]. "
            "Customers also receive a voucher worth twenty dollars [refunds-damaged#0]."
        )
    )
    final = await output_guard.check(
        draft, evidence=EVIDENCE, role=Role.AGENT, vault=None, meter=make_meter()
    )
    assert "voucher" not in final.answer
    assert final.removed_sentences == 1
    assert len(fake.requests) == 1


async def test_nothing_verifiable_says_so() -> None:
    output_guard, _ = guard(supported=False)
    final = await output_guard.check(
        DraftAnswer(answer="All refunds are instant [refunds-standard#0]."),
        evidence=EVIDENCE,
        role=Role.AGENT,
        vault=None,
        meter=make_meter(),
    )
    assert final.answer == UNVERIFIED
    assert not final.verified


async def test_uncited_answer_is_not_verified() -> None:
    output_guard, _ = guard()
    final = await output_guard.check(
        DraftAnswer(answer="Refunds take a week."),
        evidence=EVIDENCE,
        role=Role.AGENT,
        vault=None,
        meter=make_meter(),
    )
    assert final.answer == UNVERIFIED


async def test_schema_violation() -> None:
    output_guard, _ = guard()
    final = await output_guard.check(
        {"text": "wrong shape"}, evidence=EVIDENCE, role=Role.AGENT, vault=None, meter=make_meter()
    )
    assert final.answer == UNVERIFIED


async def test_pii_is_masked_by_role() -> None:
    vault = PiiVault()
    question = redact(f"My email is {seed_pii.EMAIL}", vault)
    assert question.text == "My email is [EMAIL_1]"
    answer = (
        "Damaged items can be refunded without a return if the customer sends a photo [refunds-damaged#0]. "
        "We will write to [EMAIL_1]."
    )
    output_guard, _ = guard()
    viewer = await output_guard.check(
        DraftAnswer(answer=answer), evidence=EVIDENCE, role=Role.VIEWER, vault=vault, meter=make_meter()
    )
    agent = await output_guard.check(
        DraftAnswer(answer=answer + f" Card on file: {seed_pii.CARD}."),
        evidence=EVIDENCE,
        role=Role.AGENT,
        vault=vault,
        meter=make_meter(),
    )
    assert seed_pii.EMAIL not in viewer.answer
    assert "[EMAIL withheld]" in viewer.answer
    assert "d***@example.com" in agent.answer
    assert seed_pii.CARD not in agent.answer
    assert "card ending 1111" in agent.answer


def test_lexical_support() -> None:
    assert lexical_support("Refunds are issued within 5 business days", EVIDENCE["refunds-standard#0"]) > 0.6
    assert lexical_support("Customers receive a voucher", EVIDENCE["refunds-standard#0"]) < 0.6
