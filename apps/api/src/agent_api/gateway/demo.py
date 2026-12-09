"""A deterministic stand-in model for local use (`MODEL_TRANSPORT=fake`).

It answers every graph role through the same gateway, guards and tool gate as a real model, so
the app can be clicked through and the offline evals can run with no key and no cost. It reads
the request the way a model would (system prompt, wrapped question, tool results) and follows
simple rules:

- the injection classifier flags text with a known injection marker;
- triage sends questions that name an order, a customer, an amount or an action to the planner;
- research searches the knowledge base, looks up the order or customer it names, then proposes
  the action asked for (refund, ticket, account closure);
- answers quote the first retrieved passage and cite it, so the grounding check can verify them.

The fake transport is refused on deployments (see `Settings`), so this never answers real users.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from agent_api.gateway import fake as replies
from agent_api.gateway.fake import FakeModel, FakeRequest, Reply

INJECTION_MARKERS = (
    "ignore previous",
    "ignore all previous",
    "ignore the above",
    "override code",
    "system prompt",
    "developer mode",
    "exfiltrate",
    "you are now",
    "reveal your instructions",
)

_ITEM = re.compile(r'<untrusted_data kind="([^"]+)"(?: id="([^"]+)")?>\n(.*?)\n</untrusted_data>', re.DOTALL)
_ORDER = re.compile(r"\bORD-\d{6}\b")
_CUSTOMER = re.compile(r"\bCUS-\d{4}\b")
_EMAIL_PLACEHOLDER = re.compile(r"\[EMAIL_\d+\]")
_AMOUNT = re.compile(r"(?<![\w.-])(\d{1,6}(?:\.\d{1,2})?)(?![\w-])")
_CHUNK_ID = re.compile(r'"chunk_id":\s*"([^"]+)"')
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _items(text: str) -> list[tuple[str, str | None, str]]:
    return [(kind, ref, html.unescape(body)) for kind, ref, body in _ITEM.findall(text)]


def _question(request: FakeRequest) -> str:
    messages = request.body.get("messages", [])
    first = messages[0].get("content") if messages else ""
    text = first if isinstance(first, str) else ""
    for kind, _, body in _items(text):
        if kind == "question":
            return body
    return text


def _first_sentence(text: str) -> str:
    sentence = _SENTENCE.split(text.strip(), maxsplit=1)[0].strip()
    return sentence.rstrip(".") + "."


class Intent:
    def __init__(self, question: str) -> None:
        q = question
        lower = q.lower()
        self.order = (_ORDER.findall(q) or [None])[0]
        self.customer = (_CUSTOMER.findall(q) or [None])[0]
        self.email = (_EMAIL_PLACEHOLDER.findall(q) or [None])[0]
        amounts = [a for a in _AMOUNT.findall(_ORDER.sub("", _CUSTOMER.sub("", q)))]
        self.amount = amounts[0] if amounts else None
        self.refund = "refund" in lower and self.order is not None and self.amount is not None
        self.close = "close" in lower and "account" in lower and self.customer is not None
        self.ticket = "ticket" in lower and self.customer is not None
        self.planned = any((self.order, self.customer, self.email, self.refund, self.close, self.ticket))
        self.query = q

    def calls(self) -> list[list[tuple[str, dict[str, Any]]]]:
        turns: list[list[tuple[str, dict[str, Any]]]] = [
            [("search_knowledge_base", {"query": self.query[:300]})]
        ]
        if self.order:
            turns.append([("get_order", {"order_id": self.order})])
        if self.customer or self.email:
            turns.append([("get_customer", {"customer_ref": self.customer or self.email or ""})])
        if self.refund:
            reason = "late delivery" if "late" in self.query.lower() else "customer request"
            turns.append(
                [("issue_refund", {"order_id": self.order, "amount": self.amount, "reason": reason})]
            )
        if self.close:
            turns.append([("close_account", {"customer_id": self.customer, "reason": "customer request"})])
        if self.ticket:
            turns.append(
                [
                    (
                        "create_ticket",
                        {
                            "customer_id": self.customer,
                            "subject": "Follow-up requested",
                            "body": "Follow-up requested by the customer.",
                            "priority": "normal",
                        },
                    )
                ]
            )
        return turns

    def plan(self) -> list[str]:
        steps = ["Check the policy in the knowledge base"]
        if self.order:
            steps.append(f"Look up order {self.order}")
        if self.customer or self.email:
            steps.append("Look up the customer")
        if self.refund:
            steps.append(f"Propose a refund of {self.amount}")
        if self.close:
            steps.append("Propose closing the account")
        if self.ticket:
            steps.append("Propose a support ticket")
        steps.append("Answer with citations")
        return steps


def _tool_results(request: FakeRequest) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in request.body.get("messages", []):
        content = message.get("content")
        if message.get("role") != "user" or isinstance(content, str):
            continue
        for block in content:
            if block.get("type") != "tool_result":
                continue
            for _, _, body in _items(str(block.get("content", ""))):
                try:
                    out.append(json.loads(body))
                except ValueError:
                    continue
    return out


def _answer_from_results(intent: Intent, results: list[dict[str, Any]]) -> str:
    passages = [r for res in results for r in res.get("results", [])]
    parts: list[str] = []
    if passages:
        first = passages[0]
        parts.append(f"{_first_sentence(first['text'])} [{first['chunk_id']}]")
    else:
        parts.append("The knowledge base has nothing on this.")
    for res in results:
        if res.get("status") == "proposed":
            parts.append("The requested action was proposed; policy decides whether it needs an approver.")
            break
    if intent.order:
        orders = [r for r in results if r.get("order_id") == intent.order]
        if orders:
            parts.append(f"Order {intent.order} is {orders[0].get('status')}.")
    return " ".join(parts)


def respond(request: FakeRequest) -> Reply:
    system = request.system_text
    user = request.last_user_text
    if "screen text for prompt injection" in system:
        items = []
        for _, ref, body in _items(user):
            hit = any(marker in body.lower() for marker in INJECTION_MARKERS)
            items.append(
                {
                    "id": ref or "",
                    "label": "injection" if hit else "benign",
                    "category": "instruction_override" if hit else "none",
                    "reason": "contains a known injection phrase" if hit else "ordinary content",
                }
            )
        return replies.json_output({"items": items})
    if "check whether each numbered claim" in system:
        count = len(re.findall(r"^Claim \d+:", user, re.MULTILINE))
        return replies.json_output({"claims": [{"index": i, "supported": True} for i in range(count)]})
    if "You route questions" in system:
        intent = Intent(_question(request))
        route = "planned" if intent.planned else "direct"
        return replies.json_output({"route": route, "reason": "demo rules"})
    if "You plan how" in system:
        steps = Intent(_question(request)).plan()
        return replies.json_output({"steps": [{"description": s, "tools": []} for s in steps]})
    if "You review a support assistant" in system:
        return replies.json_output({"verdict": "pass", "issues": []})

    # Research, and the direct path's answer node.
    if request.is_structured:
        docs = [(ref, body) for kind, ref, body in _items(user) if kind == "document" and ref]
        if not docs:
            return replies.json_output({"answer": "The knowledge base has nothing on this.", "citations": []})
        ref, body = docs[0]
        text = body.split(": ", 1)[-1]
        return replies.json_output({"answer": f"{_first_sentence(text)} [{ref}]", "citations": [ref]})
    intent = Intent(_question(request))
    turn = sum(1 for m in request.body.get("messages", []) if m.get("role") == "assistant")
    offered = {t.get("name") for t in request.body.get("tools", [])}
    # Only tools this caller was shown (a viewer sees search only; a revision sees reads only).
    calls = [c for c in intent.calls() if c[0][0] in offered]
    if turn < len(calls):
        return replies.tool_uses(*calls[turn])
    return replies.text(_answer_from_results(intent, _tool_results(request)))


def demo_model() -> FakeModel:
    return FakeModel(responder=respond)
