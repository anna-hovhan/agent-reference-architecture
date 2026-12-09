"""One run is one trace: request, run, every node, model call and tool call share a trace id,
and no span carries the question, an answer or personal data."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_api.app import create_app
from agent_api.observability.tracing import instrument_app
from agent_api.services import build_services
from tests.e2e.test_runs import AGENT, LEAD, auth
from tests.support.auth import FakeIdentityProvider, oidc_settings
from tests.support.scenario import events, final

_EXPORTER = InMemorySpanExporter()


@pytest.fixture(scope="module", autouse=True)
def provider() -> None:
    current = trace.get_tracer_provider()
    if not isinstance(current, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
        current = trace.get_tracer_provider()
    assert isinstance(current, TracerProvider)
    current.add_span_processor(SimpleSpanProcessor(_EXPORTER))


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    _EXPORTER.clear()
    yield _EXPORTER
    _EXPORTER.clear()


def _client(idp: FakeIdentityProvider) -> TestClient:
    settings = oidc_settings(model_transport="fake", model_max_retries=0)
    verifier, _ = idp.verifier()
    app = create_app(settings, build_services(settings, verifier=verifier))
    instrument_app(app)
    return TestClient(app)


def _names(items: list[ReadableSpan]) -> list[str]:
    return [s.name for s in items]


QUESTION = "Refund 120.00 on order ORD-100232, it arrived late. Reach me at jo.doe@example.com"


def test_one_invocation_is_one_trace(idp: FakeIdentityProvider, spans: InMemorySpanExporter) -> None:
    with _client(idp) as client:
        body = client.post("/api/runs", json={"question": QUESTION}, headers=auth(idp, AGENT)).text
    run_id = events(body)[0][1]["run_id"]
    finished = list(spans.get_finished_spans())
    run_spans = [s for s in finished if s.name == "agent.run"]
    assert len(run_spans) == 1
    trace_id = run_spans[0].context.trace_id
    in_trace = [s for s in finished if s.context.trace_id == trace_id]
    names = _names(in_trace)

    # The HTTP server span is the root; the run span hangs under it.
    assert any(s.kind == trace.SpanKind.SERVER for s in in_trace)
    for node in ("node.input_guard", "node.triage", "node.planner", "node.research", "node.approval"):
        assert node in names, node
    assert names.count("model.call") >= 4
    assert "anthropic.messages.create" in names or any(n.startswith("anthropic.") for n in names)
    assert {"tool.call"} <= set(names)
    tools = {s.attributes.get("agent.tool") for s in in_trace if s.name == "tool.call" and s.attributes}
    # The refund is only proposed here (it waits for approval), so it is not a tool call yet.
    assert {"search_knowledge_base", "get_order"} <= tools
    assert "issue_refund" not in tools

    # Every model and tool span is inside the run, and carries the run id.
    by_id = {s.context.span_id: s for s in in_trace}
    run_span_id = run_spans[0].context.span_id
    for s in in_trace:
        if s.name in ("model.call", "tool.call") or s.name.startswith("node."):
            assert s.attributes
            assert s.attributes.get("agent.run_id") == run_id
            parent = s.parent
            while parent is not None and parent.span_id != run_span_id:
                parent = by_id[parent.span_id].parent
            assert parent is not None, f"{s.name} is not under agent.run"
    model = next(s for s in in_trace if s.name == "model.call")
    assert model.attributes
    for key in (
        "gen_ai.request.model",
        "agent.model_role",
        "gen_ai.usage.input_tokens",
        "agent.cost_micro_usd",
    ):
        assert key in model.attributes
    assert run_spans[0].attributes
    assert run_spans[0].attributes.get("enduser.role") == "agent"

    # Nothing from the question, and no email address, reaches a span.
    for s in finished:
        for value in (s.attributes or {}).values():
            text = str(value)
            assert "jo.doe" not in text
            assert "@" not in text
            assert "arrived late" not in text


def test_resume_is_its_own_trace_with_the_same_run_id(
    idp: FakeIdentityProvider, spans: InMemorySpanExporter
) -> None:
    with _client(idp) as client:
        body = client.post("/api/runs", json={"question": QUESTION}, headers=auth(idp, AGENT)).text
        run_id = events(body)[0][1]["run_id"]
        approval_id = next(d for n, d in events(body) if n == "approval_required")["approval_ids"][0]
        client.post(
            f"/api/approvals/{approval_id}/decision", json={"decision": "approve"}, headers=auth(idp, LEAD)
        )
        spans.clear()
        result = final(client.post(f"/api/runs/{run_id}/resume", headers=auth(idp, AGENT)).text)
    assert result["status"] == "completed"
    finished = list(spans.get_finished_spans())
    run_span = next(s for s in finished if s.name == "agent.run")
    assert run_span.attributes
    assert run_span.attributes.get("agent.invocation") == "resume"
    executed = [
        s
        for s in finished
        if s.name == "tool.call" and s.attributes and s.attributes.get("agent.tool") == "issue_refund"
    ]
    assert executed
    assert executed[0].context.trace_id == run_span.context.trace_id
    assert executed[0].attributes
    assert executed[0].attributes.get("agent.tool_status") == "ok"


def test_exporter_is_chosen_by_the_standard_otel_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_api.observability.tracing import exporter_from_env

    for name in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_TRACES_EXPORTER"):
        monkeypatch.delenv(name, raising=False)
    assert exporter_from_env() is None
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "console")
    assert exporter_from_env() == "console"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://collector.example.com")
    assert exporter_from_env() == "otlp"
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    assert exporter_from_env() is None
