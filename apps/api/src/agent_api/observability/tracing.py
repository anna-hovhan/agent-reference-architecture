"""OpenTelemetry tracing, switched on by the standard OTel environment variables.

- `OTEL_EXPORTER_OTLP_ENDPOINT` (or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`) set: spans go to that
  collector over OTLP/HTTP. Headers for it come from `OTEL_EXPORTER_OTLP_HEADERS`, which the
  exporter reads itself.
- `OTEL_TRACES_EXPORTER=console`: spans are printed (local debugging).
- Neither: no provider is installed and every span below is a no-op.

One run is one trace: the HTTP request span (FastAPI instrumentation) holds an `agent.run` span,
which holds one span per graph node; each node holds its `model.call` spans (and, inside them,
the Anthropic SDK's own `anthropic.messages.create` spans) and its `tool.call` spans.

Spans carry ids, roles, models, token counts and costs. They never carry prompts, answers, tool
arguments or tool results: the SDK's spans stay in `metadata_only` mode (set in `build_client`,
so an environment variable cannot switch content on).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from agent_api import __version__

TRACER_NAME = "agent_api"

_provider: Any = None


def tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME, __version__)


def exporter_from_env() -> str | None:
    if os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true":
        return None
    if os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        return "otlp"
    if os.environ.get("OTEL_TRACES_EXPORTER", "").lower() == "console":
        return "console"
    return None


def configure_tracing(service_name: str, environment: str) -> bool:
    """Install a global tracer provider if the environment asks for one. Safe to call twice."""
    global _provider
    if _provider is not None:
        return True
    kind = exporter_from_env()
    if kind is None:
        return False
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter

    exporter: SpanExporter
    if kind == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter()
    else:
        exporter = ConsoleSpanExporter()
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": os.environ.get("OTEL_SERVICE_NAME", service_name),
                "service.version": __version__,
                "deployment.environment.name": environment,
            }
        )
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _provider = provider
    return True


def instrument_app(app: Any) -> None:
    """HTTP server spans for every request. Health checks, and the per-chunk send/receive spans
    of a streamed response (one per SSE event), are left out to keep traces readable."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="api/health", exclude_spans=["send", "receive"])


def shutdown_tracing() -> None:
    if _provider is not None:
        _provider.force_flush()


@contextmanager
def span(name: str, parent: Any = None, **attributes: Any) -> Iterator[Span]:
    """A span that records an exception and sets an error status if the block raises."""
    clean = {key: value for key, value in attributes.items() if value is not None}
    with tracer().start_as_current_span(
        name, context=parent, attributes=clean, record_exception=True, set_status_on_exception=True
    ) as current:
        yield current


def set_error(current: Span, reason: str) -> None:
    current.set_attribute("agent.stop_reason", reason)
    current.set_status(Status(StatusCode.ERROR, reason))
