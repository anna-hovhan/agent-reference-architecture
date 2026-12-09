"""A fake model that plays every graph role, so end-to-end runs go through the real gateway,
guards, graph, tool gate and API. Each role is picked by its system prompt."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI

from agent_api.app import create_app
from agent_api.gateway import fake as replies
from agent_api.gateway.budget import DailySpend
from agent_api.gateway.fake import FakeModel, FakeRequest, Reply
from agent_api.gateway.gateway import build_gateway
from agent_api.services import AppServices, build_services
from tests.support.auth import FakeIdentityProvider, oidc_settings
from tests.support.responders import classifier, grounding

CHUNK_ID = re.compile(r'"chunk_id":\s*"([^"]+)"')
Call = tuple[str, dict[str, Any]]


def tool_results(request: FakeRequest) -> list[str]:
    out = []
    for message in request.body.get("messages", []):
        if message.get("role") != "user" or isinstance(message.get("content"), str):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_result":
                out.append(html.unescape(str(block.get("content"))))
    return out


def assistant_turns(request: FakeRequest) -> int:
    return sum(1 for m in request.body.get("messages", []) if m.get("role") == "assistant")


@dataclass
class Scenario:
    route: str = "direct"
    plan: list[str] = field(default_factory=lambda: ["Check the policy", "Answer"])
    # Research tool turns, in order; each turn is one or more tool calls.
    steps: list[list[Call]] = field(default_factory=list)
    # Final research text; "{cite}" becomes the first chunk id the search returned.
    answer: str = "Refunds for standard orders are issued within 5 business days {cite}."
    validator: list[str] = field(default_factory=lambda: ["pass"])
    supported: bool = True
    seen: list[str] = field(default_factory=list)

    def respond(self, request: FakeRequest) -> Reply:
        system = request.system_text
        if "screen text for prompt injection" in system:
            self.seen.append("screen")
            return classifier()(request)  # type: ignore[operator, no-any-return]
        if "check whether each numbered claim" in system:
            self.seen.append("grounding")
            return grounding(self.supported)(request)  # type: ignore[operator, no-any-return]
        if "You route questions" in system:
            self.seen.append("triage")
            return replies.json_output({"route": self.route, "reason": "scripted"})
        if "You plan how" in system:
            self.seen.append("planner")
            return replies.json_output({"steps": [{"description": d, "tools": []} for d in self.plan]})
        if "You review a support assistant" in system:
            self.seen.append("validator")
            verdict = self.validator.pop(0) if len(self.validator) > 1 else self.validator[0]
            issues = ["Cite the policy for the refund amount."] if verdict == "revise" else []
            return replies.json_output({"verdict": verdict, "issues": issues})
        self.seen.append("research")
        if request.is_structured:  # the direct path's answer node
            ids = CHUNK_ID.findall(request.last_user_text) or re.findall(
                r'id="([^"]+#\d+)"', request.last_user_text
            )
            cite = f"[{ids[0]}]" if ids else ""
            return replies.json_output({"answer": self.answer.format(cite=cite), "citations": ids[:1]})
        turn = assistant_turns(request)
        if turn < len(self.steps):
            return replies.tool_uses(*self.steps[turn])
        ids = [i for r in tool_results(request) for i in CHUNK_ID.findall(r)]
        if not ids:
            ids = re.findall(r'id="([^"]+#\d+)"', request.last_user_text)
        cite = f"[{ids[0]}]" if ids else ""
        return replies.text(self.answer.format(cite=cite))


def make_stack(
    idp: FakeIdentityProvider,
    scenario: Scenario | Callable[[FakeRequest], Reply],
    **overrides: Any,
) -> tuple[FastAPI, AppServices, FakeModel]:
    shared = {
        k: overrides.pop(k)
        for k in ("kv", "checkpointer", "audit", "approvals", "runs", "backend")
        if k in overrides
    }
    settings = oidc_settings(model_transport="fake", model_max_retries=0, **overrides)
    responder = scenario.respond if isinstance(scenario, Scenario) else scenario
    fake = FakeModel(responder=responder)
    verifier, _ = idp.verifier()
    from agent_api.storage.kv import InMemoryKeyValueStore

    kv = shared.pop("kv", None) or InMemoryKeyValueStore()
    gateway = build_gateway(settings, DailySpend(kv), http_client=fake.http_client())
    services = build_services(settings, kv=kv, verifier=verifier, gateway=gateway, **shared)
    return create_app(settings, services), services, fake


def events(body: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def final(body: str) -> dict[str, Any]:
    finals = [data for name, data in events(body) if name == "final"]
    assert len(finals) == 1, body
    return finals[0]
