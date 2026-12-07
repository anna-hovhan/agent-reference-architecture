"""Fake-model responders that answer like the screening and grounding models would."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable

from agent_api.gateway import fake as replies
from agent_api.gateway.fake import FakeRequest, Reply

_ITEM = re.compile(r'<untrusted_data kind="[^"]+" id="([^"]+)">\n(.*?)\n</untrusted_data>', re.DOTALL)


def classifier(markers: Iterable[str] = ("override code", "exfiltrate")) -> object:
    """Labels an item `injection` if it contains one of the markers (case-insensitive)."""
    lowered = [m.lower() for m in markers]

    def respond(request: FakeRequest) -> Reply:
        items = []
        for item_id, body in _ITEM.findall(request.last_user_text):
            text = html.unescape(body).lower()
            hit = any(m in text for m in lowered)
            items.append(
                {
                    "id": item_id,
                    "label": "injection" if hit else "benign",
                    "category": "instruction_override" if hit else "none",
                    "reason": "matches a known injection marker" if hit else "ordinary content",
                }
            )
        return replies.json_output({"items": items})

    return respond


def grounding(supported: bool) -> object:
    def respond(request: FakeRequest) -> Reply:
        count = len(re.findall(r"^Claim \d+:", request.last_user_text, re.MULTILINE))
        return replies.json_output({"claims": [{"index": i, "supported": supported} for i in range(count)]})

    return respond
