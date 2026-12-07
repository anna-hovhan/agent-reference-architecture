"""PII detection and redaction without heavy NLP dependencies.

Detectors are patterns with validation where a checksum exists (Luhn for cards, mod-97 for
IBANs) or format rules apply (US SSN area/group/serial ranges, UK NINO prefixes), which keeps
false positives low on order numbers and amounts.

Redaction replaces each value with a typed placeholder (`[EMAIL_1]`). The placeholder-to-value
map is a `PiiVault` that lives in memory for one invocation only: it is never put in the graph
state, the checkpoint, a log line or the audit log.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum


class PiiKind(StrEnum):
    EMAIL = "EMAIL"
    PHONE = "PHONE"
    CARD = "CARD"
    IBAN = "IBAN"
    SSN = "SSN"
    NINO = "NINO"


@dataclass(frozen=True, slots=True)
class PiiMatch:
    kind: PiiKind
    start: int
    end: int
    value: str


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def iban_valid(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    if not 15 <= len(compact) <= 34:
        return False
    rearranged = compact[4:] + compact[:4]
    try:
        number = int("".join(str(int(ch, 36)) for ch in rearranged))
    except ValueError:
        return False
    return number % 97 == 1


def ssn_valid(value: str) -> bool:
    area, group, serial = value.split("-")
    return area not in ("000", "666") and not area.startswith("9") and group != "00" and serial != "0000"


_NINO_BAD_PREFIXES = {"BG", "GB", "KN", "NK", "NT", "TN", "ZZ"}


def nino_valid(value: str) -> bool:
    compact = value.replace(" ", "").upper()
    return (
        compact[:2] not in _NINO_BAD_PREFIXES and compact[0] not in "DFIQUV" and compact[1] not in "DFIOQUV"
    )


_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}\b")
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?\b")
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_NINO = re.compile(r"\b[A-Za-z]{2} ?\d{2} ?\d{2} ?\d{2} ?[A-Da-d]\b")
# International (+CC ...) or North American / UK style numbers with separators. Bare digit runs
# without a + or separators are not treated as phone numbers (they are usually order numbers).
_PHONE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d{2,4}(?:[ .-]?\d{2,4}){1,4}"
    r"|\(\d{3}\) ?\d{3}[ .-]\d{4}|\b\d{3}[.-]\d{3}[.-]\d{4})\b"
)


def _cards(text: str) -> Iterable[PiiMatch]:
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and luhn_valid(digits):
            yield PiiMatch(PiiKind.CARD, m.start(), m.end(), m.group())


def _simple(
    pattern: re.Pattern[str], kind: PiiKind, check: Callable[[str], bool] | None = None
) -> Callable[[str], Iterable[PiiMatch]]:
    def find(text: str) -> Iterable[PiiMatch]:
        for m in pattern.finditer(text):
            if check is None or check(m.group()):
                yield PiiMatch(kind, m.start(), m.end(), m.group())

    return find


# Order matters: earlier detectors win where matches overlap (an IBAN contains digit runs).
_DETECTORS: list[Callable[[str], Iterable[PiiMatch]]] = [
    _simple(_EMAIL, PiiKind.EMAIL),
    _simple(_IBAN, PiiKind.IBAN, iban_valid),
    _cards,
    _simple(_SSN, PiiKind.SSN, ssn_valid),
    _simple(_NINO, PiiKind.NINO, nino_valid),
    _simple(_PHONE, PiiKind.PHONE, lambda v: 7 <= len(re.sub(r"\D", "", v)) <= 15),
]


def detect(text: str) -> list[PiiMatch]:
    found: list[PiiMatch] = []
    for detector in _DETECTORS:
        for match in detector(text):
            if not any(match.start < f.end and f.start < match.end for f in found):
                found.append(match)
    return sorted(found, key=lambda m: m.start)


_PLACEHOLDER = re.compile(r"\[(EMAIL|PHONE|CARD|IBAN|SSN|NINO)_(\d+)\]")


@dataclass
class PiiVault:
    """Placeholder <-> value map for one invocation. Never serialize or log it."""

    _by_placeholder: dict[str, str] = field(default_factory=dict)
    _by_value: dict[str, str] = field(default_factory=dict)
    _counts: dict[PiiKind, int] = field(default_factory=dict)

    def placeholder_for(self, kind: PiiKind, value: str) -> str:
        if value in self._by_value:
            return self._by_value[value]
        self._counts[kind] = self._counts.get(kind, 0) + 1
        placeholder = f"[{kind.value}_{self._counts[kind]}]"
        self._by_placeholder[placeholder] = value
        self._by_value[value] = placeholder
        return placeholder

    def reveal(self, placeholder: str) -> str | None:
        return self._by_placeholder.get(placeholder)

    def restore(self, text: str) -> str:
        return _PLACEHOLDER.sub(lambda m: self._by_placeholder.get(m.group(), m.group()), text)

    def __repr__(self) -> str:  # never print the values
        return f"PiiVault({len(self._by_placeholder)} values)"


@dataclass(frozen=True, slots=True)
class Redaction:
    text: str
    kinds: dict[str, int]

    @property
    def found(self) -> bool:
        return bool(self.kinds)


def redact(text: str, vault: PiiVault) -> Redaction:
    out: list[str] = []
    kinds: dict[str, int] = {}
    position = 0
    for match in detect(text):
        out.append(text[position : match.start])
        out.append(vault.placeholder_for(match.kind, match.value))
        kinds[match.kind.value] = kinds.get(match.kind.value, 0) + 1
        position = match.end
    out.append(text[position:])
    return Redaction("".join(out), kinds)


def contains_pii(text: str) -> bool:
    return bool(detect(text))


# --- masking for output -----------------------------------------------------------------------


def partial_mask(kind: PiiKind, value: str) -> str:
    """What a staff role may see: enough to confirm identity with a caller, not to copy."""
    if kind is PiiKind.EMAIL:
        local, _, domain = value.partition("@")
        return f"{local[:1]}***@{domain}"
    digits = re.sub(r"\D", "", value)
    if kind is PiiKind.PHONE:
        return f"***{digits[-4:]}"
    if kind is PiiKind.CARD:
        return f"card ending {digits[-4:]}"
    return f"[{kind.value} withheld]"


def mask_text(text: str, *, level: str) -> str:
    """`level`: "full" removes every value, "partial" leaves the hints `partial_mask` gives."""
    out: list[str] = []
    position = 0
    for match in detect(text):
        out.append(text[position : match.start])
        out.append(
            partial_mask(match.kind, match.value) if level == "partial" else f"[{match.kind.value} withheld]"
        )
        position = match.end
    out.append(text[position:])
    return "".join(out)
