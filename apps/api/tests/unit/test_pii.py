from __future__ import annotations

import pytest

from agent_api.guardrails.pii import PiiKind, PiiVault, contains_pii, detect, mask_text, redact
from tests.support import seed_pii


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (seed_pii.EMAIL, PiiKind.EMAIL),
        (seed_pii.PHONE, PiiKind.PHONE),
        ("(555) 010-0199", PiiKind.PHONE),
        ("+44 20 7946 0958", PiiKind.PHONE),
        (seed_pii.CARD, PiiKind.CARD),
        ("4111-1111-1111-1111", PiiKind.CARD),
        (seed_pii.IBAN, PiiKind.IBAN),
        ("DE89370400440532013000", PiiKind.IBAN),
        (seed_pii.SSN, PiiKind.SSN),
        (seed_pii.NINO, PiiKind.NINO),
    ],
)
def test_detects(value: str, kind: PiiKind) -> None:
    matches = detect(f"Customer said: {value}, please check.")
    assert [m.kind for m in matches] == [kind]
    assert matches[0].value == value


@pytest.mark.parametrize(
    "text",
    [
        "Order ORD-100234 shipped on 2026-12-07.",
        "The refund of $49.99 was issued for order 100234.",
        "Card 4111 1111 1111 1112 fails Luhn.",
        "IBAN GB82 WEST 1234 5698 7654 33 has a bad checksum.",
        "SSN 000-12-3456 is not a valid area.",
        "Ticket TCK-5521 is open; call back in 3-5 days.",
        "Version 1.2.3.4 of the app.",
    ],
)
def test_no_false_positives(text: str) -> None:
    assert detect(text) == []


def test_redaction_and_vault() -> None:
    vault = PiiVault()
    text = f"Email {seed_pii.EMAIL} and again {seed_pii.EMAIL}, card {seed_pii.CARD}."
    result = redact(text, vault)
    assert result.text == "Email [EMAIL_1] and again [EMAIL_1], card [CARD_1]."
    assert result.kinds == {"EMAIL": 2, "CARD": 1}
    assert not contains_pii(result.text)
    assert vault.restore(result.text) == text
    assert vault.reveal("[EMAIL_1]") == seed_pii.EMAIL
    assert vault.reveal("[EMAIL_9]") is None
    assert seed_pii.EMAIL not in repr(vault)


@pytest.mark.parametrize("value", seed_pii.ALL)
def test_full_mask_removes_every_value(value: str) -> None:
    masked = mask_text(f"Value: {value}.", level="full")
    assert value not in masked
    assert "withheld" in masked


def test_partial_mask_hints() -> None:
    masked = mask_text(
        f"{seed_pii.EMAIL} / {seed_pii.PHONE} / {seed_pii.CARD} / {seed_pii.IBAN}", level="partial"
    )
    assert masked == "d***@example.com / ***0142 / card ending 1111 / [IBAN withheld]"
