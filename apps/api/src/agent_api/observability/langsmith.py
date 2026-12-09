"""LangSmith tracing, off unless `LANGSMITH_TRACING=true` (with `LANGSMITH_API_KEY` set).

When on, LangGraph sends each run's node inputs and outputs to LangSmith through its own
callbacks, and the model gateway records every model call as an `llm` run with its token usage
(see `ModelGateway._send`). What is sent is already redacted (the graph state and the prompts
hold placeholders, not personal data). As a second line, the client below passes every input,
output and metadata dict through `scrub` before upload: personal data found in strings is
replaced with its kind, and objects that are not plain data (the per-invocation context, which
holds the raw question and the PII vault) are replaced with their type name.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

from agent_api.config import Settings
from agent_api.guardrails.pii import detect

SECRET_KEYS = frozenset(
    {"raw_question", "vault", "authorization", "api_key", "token", "credential", "extra_headers", "context"}
)

_enabled = False


def enabled_from_env() -> bool:
    return os.environ.get("LANGSMITH_TRACING", os.environ.get("LANGCHAIN_TRACING_V2", "")).lower() == "true"


def scrub_text(text: str) -> str:
    matches = sorted(detect(text), key=lambda m: m.start, reverse=True)
    for match in matches:
        text = f"{text[: match.start]}[{match.kind.value.upper()}]{text[match.end :]}"
    return text


def scrub(value: Any, depth: int = 0) -> Any:
    if depth > 12:
        return "[truncated]"
    if isinstance(value, str):
        return scrub_text(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, Mapping):
        return {
            str(k): "[hidden]" if str(k).lower() in SECRET_KEYS else scrub(v, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [scrub(v, depth + 1) for v in value]
    if hasattr(value, "model_dump"):
        return scrub(value.model_dump(mode="json"), depth + 1)
    return f"[{type(value).__name__}]"


def _scrub_dict(value: dict[str, Any]) -> dict[str, Any]:
    result = scrub(value)
    return result if isinstance(result, dict) else {}


def configure_langsmith(settings: Settings) -> bool:
    """Install a LangSmith client that scrubs what it uploads. Returns whether tracing is on."""
    global _enabled
    if not enabled_from_env():
        return False
    import langsmith

    client = langsmith.Client(hide_inputs=_scrub_dict, hide_outputs=_scrub_dict, hide_metadata=_scrub_dict)
    langsmith.configure(
        client=client,
        enabled=True,
        project_name=os.environ.get("LANGSMITH_PROJECT", f"{settings.service_name}-{settings.environment}"),
    )
    _enabled = True
    return True


def is_enabled() -> bool:
    return _enabled


@asynccontextmanager
async def llm_run(*, model: str, role: str, request: dict[str, Any]) -> AsyncIterator[Any]:
    """One model call as a LangSmith `llm` run. Yields the run (or None when tracing is off);
    the caller ends it with `finish_llm_run`."""
    if not _enabled:
        yield None
        return
    import langsmith

    inputs = {
        "messages": request.get("messages", []),
        "system": request.get("system"),
        "tools": request.get("tools"),
    }
    async with langsmith.trace(
        name=f"model.{role}",
        run_type="llm",
        inputs=inputs,
        metadata={"ls_provider": "anthropic", "ls_model_name": model, "model_role": role},
    ) as run:
        yield run


def finish_llm_run(run: Any, message: Any, usage: Any, cost_micro_usd: int) -> None:
    if run is None:
        return
    content = [block.to_dict(mode="json") for block in getattr(message, "content", [])]
    run.end(
        outputs={
            "content": content,
            "stop_reason": getattr(message, "stop_reason", None),
            "usage_metadata": {
                "input_tokens": usage.input_tokens
                + usage.cache_read_input_tokens
                + usage.cache_creation_input_tokens,
                "output_tokens": usage.output_tokens,
                "total_tokens": usage.input_tokens
                + usage.cache_read_input_tokens
                + usage.cache_creation_input_tokens
                + usage.output_tokens,
                "input_token_details": {
                    "cache_read": usage.cache_read_input_tokens,
                    "cache_creation": usage.cache_creation_input_tokens,
                },
            },
            "cost_usd": cost_micro_usd / 1_000_000,
        }
    )
