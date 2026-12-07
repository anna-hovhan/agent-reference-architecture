"""A scripted stand-in for the Messages API, for tests and offline runs.

It is an HTTP transport, not a mock of the gateway: the real `AsyncAnthropic` client sends real
request bodies to it and parses its JSON responses, so every gateway path (create, the parse
helper, count_tokens, typed errors, usage and stop reasons) runs exactly as in production.

It also rejects what the real API rejects for these models: sampling parameters, thinking
budgets, forced tool choice, assistant prefill, and content blocks that were not passed back
unchanged (thinking signatures and tool_use blocks must round-trip byte for byte).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2

Reply = dict[str, Any]


@dataclass
class FakeRequest:
    path: str
    body: dict[str, Any]
    raw: bytes
    headers: dict[str, str]

    @property
    def prefix_bytes(self) -> bytes:
        """The cacheable prefix in render order: tools, then system."""
        return _canonical({"tools": self.body.get("tools"), "system": self.body.get("system")})

    @property
    def last_user_text(self) -> str:
        for message in reversed(self.body.get("messages", [])):
            if message.get("role") != "user":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content
            return " ".join(
                str(block.get("text") or block.get("content") or "")
                for block in content
                if isinstance(block, dict)
            )
        return ""

    @property
    def system_text(self) -> str:
        system = self.body.get("system")
        if isinstance(system, str):
            return system
        return "\n".join(block.get("text", "") for block in system or [])

    @property
    def is_structured(self) -> bool:
        return "format" in (self.body.get("output_config") or {})


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _tokens(data: bytes | str) -> int:
    size = len(data.encode() if isinstance(data, str) else data)
    return max(1, math.ceil(size / 4))


# --- reply builders ---------------------------------------------------------------------------


def text(answer: str, *, thinking: bool = True, usage: dict[str, int] | None = None) -> Reply:
    blocks: list[dict[str, Any]] = [{"type": "text", "text": answer}]
    return {"content": blocks, "stop_reason": "end_turn", "thinking": thinking, "usage": usage or {}}


def json_output(value: Any, *, usage: dict[str, int] | None = None) -> Reply:
    """A structured-output reply: the JSON text the parse helper turns into the model."""
    return text(json.dumps(value), usage=usage)


def tool_use(
    name: str, tool_input: dict[str, Any], *, preamble: str | None = None, usage: dict[str, int] | None = None
) -> Reply:
    blocks: list[dict[str, Any]] = []
    if preamble:
        blocks.append({"type": "text", "text": preamble})
    blocks.append({"type": "tool_use", "name": name, "input": tool_input})
    return {"content": blocks, "stop_reason": "tool_use", "thinking": True, "usage": usage or {}}


def tool_uses(*calls: tuple[str, dict[str, Any]]) -> Reply:
    blocks = [{"type": "tool_use", "name": name, "input": args} for name, args in calls]
    return {"content": blocks, "stop_reason": "tool_use", "thinking": True, "usage": {}}


def refusal(category: str | None = "cyber", explanation: str | None = "Declined by policy.") -> Reply:
    return {
        "content": [],
        "stop_reason": "refusal",
        "stop_details": {"type": "refusal", "category": category, "explanation": explanation},
        "thinking": False,
        "usage": {},
    }


def truncated(partial: str = "The answer starts", stop_reason: str = "max_tokens") -> Reply:
    return {
        "content": [{"type": "text", "text": partial}],
        "stop_reason": stop_reason,
        "thinking": True,
        "usage": {},
    }


def error(status: int, error_type: str = "api_error", message: str = "Scripted error") -> Reply:
    return {"http_status": status, "error": {"type": error_type, "message": message}}


Responder = Callable[[FakeRequest], Reply]


@dataclass
class FakeModel:
    """Queue replies with `add`, or set `responder` to answer by request content."""

    responder: Responder | None = None
    script: deque[Reply] = field(default_factory=deque)
    requests: list[FakeRequest] = field(default_factory=list)
    count_requests: list[FakeRequest] = field(default_factory=list)
    _issued: dict[str, dict[str, Any]] = field(default_factory=dict)
    _seen_prefixes: set[str] = field(default_factory=set)
    _ids: itertools.count[int] = field(default_factory=itertools.count)

    def add(self, *replies: Reply) -> FakeModel:
        self.script.extend(replies)
        return self

    @property
    def message_requests(self) -> list[FakeRequest]:
        return self.requests

    def http_client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=httpx2.MockTransport(self._handle))

    # --- transport ----------------------------------------------------------------------------
    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        raw = request.read()
        body = json.loads(raw) if raw else {}
        fake_request = FakeRequest(
            request.url.path, body, raw, {k.lower(): v for k, v in request.headers.items()}
        )
        problem = self._validate(fake_request)
        if problem:
            return self._error_response(400, "invalid_request_error", problem)
        if request.url.path == "/v1/messages/count_tokens":
            self.count_requests.append(fake_request)
            return httpx2.Response(200, json={"input_tokens": self._prompt_tokens(fake_request)})
        if request.url.path != "/v1/messages":
            return self._error_response(404, "not_found_error", f"No fake route for {request.url.path}")
        self.requests.append(fake_request)
        if self.script:
            reply = self.script.popleft()
        elif self.responder is not None:
            reply = self.responder(fake_request)
        else:
            return self._error_response(500, "api_error", "Fake model script is exhausted")
        if "http_status" in reply:
            return self._error_response(
                reply["http_status"], reply["error"]["type"], reply["error"]["message"]
            )
        return httpx2.Response(200, json=self._message(fake_request, reply))

    def _error_response(self, status: int, error_type: str, message: str) -> httpx2.Response:
        headers = {"retry-after": "0"} if status in (429, 529) else {}
        return httpx2.Response(
            status, json={"type": "error", "error": {"type": error_type, "message": message}}, headers=headers
        )

    def _validate(self, req: FakeRequest) -> str | None:
        body = req.body
        for name in ("temperature", "top_p", "top_k"):
            if name in body:
                return f"{name} is not supported on this model"
        thinking = body.get("thinking") or {}
        if thinking.get("type") == "enabled" or "budget_tokens" in thinking:
            return "thinking.type 'enabled' and budget_tokens are not supported; use adaptive thinking"
        if (body.get("tool_choice") or {}).get("type") in ("any", "tool"):
            return "forced tool_choice is not supported with thinking"
        messages = body.get("messages", [])
        if messages and messages[-1].get("role") == "assistant":
            return "assistant prefill is not supported on this model"
        for message in messages:
            if message.get("role") != "assistant" or not isinstance(message.get("content"), list):
                continue
            for block in message["content"]:
                key = block.get("id") or block.get("signature")
                if key in self._issued and self._issued[key] != block:
                    return "content blocks from a previous response must be passed back unchanged"
        return None

    def _prompt_tokens(self, req: FakeRequest) -> int:
        return _tokens(
            _canonical({k: req.body.get(k) for k in ("tools", "system", "messages", "output_config")})
        )

    def _message(self, req: FakeRequest, reply: Reply) -> dict[str, Any]:
        n = next(self._ids)
        content: list[dict[str, Any]] = []
        if reply.get("thinking"):
            content.append({"type": "thinking", "thinking": "", "signature": f"sig_fake_{n:04d}"})
        for i, block in enumerate(reply["content"]):
            block = dict(block)
            if block["type"] == "tool_use":
                block.setdefault("id", f"toolu_fake_{n:04d}_{i}")
            content.append(block)
        for block in content:
            key = block.get("id") or block.get("signature")
            if key:
                self._issued[key] = block

        usage = self._usage(req, content)
        usage.update(reply.get("usage") or {})
        return {
            "id": f"msg_fake_{n:04d}",
            "type": "message",
            "role": "assistant",
            "model": req.body.get("model"),
            "content": content,
            "stop_reason": reply["stop_reason"],
            "stop_sequence": None,
            "stop_details": reply.get("stop_details"),
            "usage": usage,
        }

    def _usage(self, req: FakeRequest, content: list[dict[str, Any]]) -> dict[str, int]:
        total = self._prompt_tokens(req)
        cached = _uses_cache(req.body)
        prefix_tokens = _tokens(req.prefix_bytes) if cached else 0
        prefix_tokens = min(prefix_tokens, total - 1) if total > 1 else 0
        creation = read = 0
        if prefix_tokens:
            digest = hashlib.sha256(req.prefix_bytes).hexdigest()
            if digest in self._seen_prefixes:
                read = prefix_tokens
            else:
                creation = prefix_tokens
                self._seen_prefixes.add(digest)
        output = sum(_tokens(json.dumps(b)) for b in content) + (40 if content else 0)
        return {
            "input_tokens": total - creation - read,
            "output_tokens": output,
            "cache_creation_input_tokens": creation,
            "cache_read_input_tokens": read,
        }


def _uses_cache(body: dict[str, Any]) -> bool:
    if body.get("cache_control"):
        return True
    system = body.get("system")
    if isinstance(system, list) and any("cache_control" in block for block in system):
        return True
    return any("cache_control" in tool for tool in body.get("tools") or [])
