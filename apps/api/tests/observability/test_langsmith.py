"""LangSmith is off by default; when on, what it uploads is scrubbed and model calls carry usage."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest

from agent_api.gateway.gateway import Usage
from agent_api.graph.context import Invocation
from agent_api.observability import langsmith as ls_mod
from tests.support.auth import oidc_settings


def test_scrub_removes_personal_data_and_opaque_objects() -> None:
    class Opaque:
        raw_question = "my email is jo@example.com"

    data = {
        "question": "Mail jo@example.com or call +1 555-0101, card 4111 1111 1111 1111",
        "raw_question": "secret",
        "nested": [{"text": "write to jo@example.com"}],
        "ctx": Opaque(),
        "n": 3,
    }
    out = ls_mod.scrub(data)
    text = str(out)
    assert "jo@example.com" not in text
    assert "4111" not in text
    assert "555-0101" not in text
    assert out["raw_question"] == "[hidden]"
    assert out["ctx"] == "[Opaque]"
    assert out["n"] == 3


def test_scrub_hides_the_invocation_context() -> None:
    assert ls_mod.scrub({"context": object()})["context"] == "[hidden]"
    assert ls_mod.scrub(Invocation.__new__(Invocation)) == "[Invocation]"


def test_off_unless_the_environment_turns_it_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    monkeypatch.delenv("LANGCHAIN_TRACING_V2", raising=False)
    assert ls_mod.configure_langsmith(oidc_settings()) is False


def test_on_installs_a_scrubbing_client(monkeypatch: pytest.MonkeyPatch) -> None:
    import langsmith

    seen: dict[str, Any] = {}

    class FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            seen["client"] = kwargs

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(langsmith, "Client", FakeClient)
    monkeypatch.setattr(langsmith, "configure", lambda **kw: seen.setdefault("configure", kw))
    monkeypatch.setattr(ls_mod, "_enabled", False)
    try:
        assert ls_mod.configure_langsmith(oidc_settings()) is True
        hide = seen["client"]["hide_inputs"]
        assert hide({"q": "jo@example.com"}) == {"q": "[EMAIL]"}
        assert seen["configure"]["enabled"] is True
    finally:
        ls_mod._enabled = False


async def test_model_calls_are_llm_runs_with_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    import langsmith

    runs: list[dict[str, Any]] = []

    class Run:
        def end(self, outputs: dict[str, Any]) -> None:
            runs[-1]["outputs"] = outputs

    @asynccontextmanager
    async def trace(**kwargs: Any) -> Any:
        runs.append(kwargs)
        yield Run()

    monkeypatch.setattr(langsmith, "trace", trace)
    monkeypatch.setattr(ls_mod, "_enabled", True)

    class Message:
        stop_reason = "end_turn"
        content: tuple[Any, ...] = ()

    usage = Usage(input_tokens=10, output_tokens=5, cache_read_input_tokens=2, cache_creation_input_tokens=0)
    async with ls_mod.llm_run(model="claude-sonnet-5-5", role="research", request={"messages": []}) as run:
        ls_mod.finish_llm_run(run, Message(), usage, 1234)
    assert runs[0]["run_type"] == "llm"
    assert runs[0]["metadata"]["ls_model_name"] == "claude-sonnet-5-5"
    assert runs[0]["outputs"]["usage_metadata"] == {
        "input_tokens": 12,
        "output_tokens": 5,
        "total_tokens": 17,
        "input_token_details": {"cache_read": 2, "cache_creation": 0},
    }
