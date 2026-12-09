"""ModelGateway: the only place that calls a model.

Every call goes through the same steps:

1. Route: the graph role picks the model, effort and output cap (`models.DEFAULT_ROUTES`).
2. Deadline: the call's timeout is the time left in the run; no time left raises
   `DeadlineExceeded` before anything is sent.
3. Budget: the prompt is counted with the API (`count_tokens`), and the worst case (every prompt
   token at the higher of input and cache-write price, plus the full output cap) is checked
   against the run's token and USD limits and the user's daily limit.
4. Call: adaptive thinking, effort in `output_config`, no sampling parameters, no forced tool
   choice, no prefill. The stable prefix (tools, then system) ends in an explicit cache
   breakpoint, so repeated calls in a run read it from the prompt cache.
5. Account: the response usage (including cache writes and reads) is priced and recorded in the
   run and the daily counter, whatever the stop reason, because every response is billed.
6. Stop reason, read before content: `refusal` raises `ModelRefused`, `max_tokens` and
   `model_context_window_exceeded` raise `OutputTruncated`; `tool_use` and `end_turn` return.

Retries are the SDK's (`max_retries`, with backoff and retry-after); none are layered on top.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
import pydantic
from anthropic import AsyncAnthropic

from agent_api.config import Settings
from agent_api.gateway.budget import CallRecord, DailySpend, RunMeter
from agent_api.gateway.errors import (
    GatewayAuthError,
    GatewayError,
    GatewayRateLimited,
    GatewayRequestError,
    GatewayUnavailable,
    ModelRefused,
    OutputTruncated,
    ProviderBudgetReached,
    StructuredOutputInvalid,
)
from agent_api.gateway.models import GraphRole, ModelKey, Route, Transport, build_routes, model_id
from agent_api.gateway.pricing import Price, Usage, build_prices, cost_micro_usd, worst_case_micro_usd
from agent_api.observability.langsmith import finish_llm_run, llm_run
from agent_api.observability.tracing import span

logger = logging.getLogger(__name__)

CACHE_BREAKPOINT = {"type": "ephemeral"}
# Below this many seconds left, a model call is not started.
MIN_CALL_SECONDS = 3.0


@dataclass
class ModelResponse:
    role: GraphRole
    model: str
    stop_reason: str
    # Content blocks as plain dicts, exactly as received (`to_dict`), so they can be stored in the
    # checkpointed state and passed back unchanged in a tool loop.
    content: list[dict[str, Any]]
    usage: Usage
    cost_micro_usd: int

    @property
    def text(self) -> str:
        return "".join(str(b.get("text", "")) for b in self.content if b.get("type") == "text")

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    def as_assistant_message(self) -> dict[str, Any]:
        return {"role": "assistant", "content": self.content}


@dataclass
class ParsedResponse[T: pydantic.BaseModel]:
    output: T
    response: ModelResponse


CredentialProvider = Callable[[], str | None]


def system_blocks(system: str | Sequence[str]) -> list[dict[str, Any]]:
    """System prompt as text blocks with the cache breakpoint on the last one. Only stable text
    belongs here: anything per-request goes in `messages`, after the cached prefix."""
    parts = [system] if isinstance(system, str) else list(system)
    blocks: list[dict[str, Any]] = [{"type": "text", "text": part} for part in parts]
    if blocks:
        blocks[-1]["cache_control"] = dict(CACHE_BREAKPOINT)
    return blocks


@dataclass
class ModelGateway:
    client: AsyncAnthropic
    transport: Transport
    daily: DailySpend
    routes: dict[GraphRole, Route]
    prices: dict[ModelKey, Price]
    credential: CredentialProvider = lambda: None
    preflight_count_tokens: bool = True
    max_retries: int = 2
    _closed: bool = field(default=False, init=False)

    # --- public API ---------------------------------------------------------------------------
    async def create(
        self,
        role: GraphRole,
        *,
        meter: RunMeter,
        system: str | Sequence[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        request: dict[str, Any] = {"system": system_blocks(system), "messages": messages}
        if tools:
            request["tools"] = tools
            # The tool loop grows `messages`; automatic caching moves a second breakpoint along it.
            request["cache_control"] = dict(CACHE_BREAKPOINT)
        message, record = await self._send(role, meter, request, output_format=None)
        return self._finish(role, message, record)

    async def parse[T: pydantic.BaseModel](
        self,
        role: GraphRole,
        output_format: type[T],
        *,
        meter: RunMeter,
        system: str | Sequence[str],
        messages: list[dict[str, Any]],
    ) -> ParsedResponse[T]:
        request: dict[str, Any] = {"system": system_blocks(system), "messages": messages}
        message, record = await self._send(role, meter, request, output_format=output_format)
        response = self._finish(role, message, record)
        parsed = None
        for block in message.content:
            parsed = getattr(block, "parsed_output", None)
            if parsed is not None:
                break
        if not isinstance(parsed, output_format):
            raise StructuredOutputInvalid("The model's structured output did not match the schema")
        return ParsedResponse(output=parsed, response=response)

    async def aclose(self) -> None:
        if not self._closed:
            self._closed = True
            await self.client.close()

    # --- internals ----------------------------------------------------------------------------
    def _model(self, role: GraphRole) -> tuple[Route, str]:
        route = self.routes[role]
        return route, model_id(route.model, self.transport)

    def _headers(self) -> dict[str, str] | None:
        token = self.credential()
        if self.transport in ("gateway", "fake"):
            if not token:
                raise GatewayAuthError(
                    "No AI Gateway credential: set AI_GATEWAY_API_KEY or use the OIDC token"
                )
            return {"Authorization": f"Bearer {token}"}
        return None

    async def _count_prompt_tokens(
        self,
        model: str,
        request: dict[str, Any],
        output_format: type[pydantic.BaseModel] | None,
        headers: Any,
    ) -> int | None:
        if not self.preflight_count_tokens:
            return None
        kwargs = {k: v for k, v in request.items() if k in ("system", "messages", "tools", "cache_control")}
        if output_format is not None:
            kwargs["output_format"] = output_format
        try:
            counted = await self.client.messages.count_tokens(
                model=model, thinking={"type": "adaptive"}, extra_headers=headers, **kwargs
            )
        except anthropic.APIError as exc:
            # Counting is a safeguard, not a dependency: fall back to the output-only check.
            logger.warning("count_tokens_failed", extra={"error": type(exc).__name__})
            return None
        return int(counted.input_tokens)

    async def _send(
        self,
        role: GraphRole,
        meter: RunMeter,
        request: dict[str, Any],
        *,
        output_format: type[pydantic.BaseModel] | None,
    ) -> tuple[Any, CallRecord]:
        route, model = self._model(role)
        with span(
            "model.call",
            **{
                "agent.run_id": meter.run_id,
                "agent.model_role": role.value,
                "gen_ai.system": "anthropic",
                "gen_ai.request.model": model,
                "gen_ai.request.max_tokens": route.max_tokens,
                "agent.effort": route.effort,
            },
        ) as current:
            message, record = await self._send_in_span(role, meter, request, route, model, output_format)
            current.set_attribute("gen_ai.response.finish_reasons", [str(message.stop_reason)])
            current.set_attribute("gen_ai.usage.input_tokens", record.usage.input_tokens)
            current.set_attribute("gen_ai.usage.output_tokens", record.usage.output_tokens)
            current.set_attribute("agent.cache_read_tokens", record.usage.cache_read_input_tokens)
            current.set_attribute("agent.cost_micro_usd", record.cost_micro_usd)
            return message, record

    async def _send_in_span(
        self,
        role: GraphRole,
        meter: RunMeter,
        request: dict[str, Any],
        route: Any,
        model: str,
        output_format: type[pydantic.BaseModel] | None,
    ) -> tuple[Any, CallRecord]:
        meter.check_deadline(need_seconds=MIN_CALL_SECONDS)
        headers = self._headers()
        price = self.prices[route.model]

        prompt_tokens = await self._count_prompt_tokens(model, request, output_format, headers)
        estimate = worst_case_micro_usd(price, prompt_tokens or 0, route.max_tokens, caching=True)
        await meter.check(
            tokens_needed=(prompt_tokens or 0) + route.max_tokens, micro_usd_needed=estimate, daily=self.daily
        )

        remaining = meter.check_deadline(need_seconds=MIN_CALL_SECONDS)
        client = self.client.with_options(
            timeout=httpx2.Timeout(remaining, connect=min(10.0, remaining)),
            # Retrying with under a minute left would only run into the deadline.
            max_retries=self.max_retries if remaining > 60 else 0,
        )
        common: dict[str, Any] = {
            "model": model,
            "max_tokens": route.max_tokens,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": route.effort},
            "extra_headers": headers,
        }
        async with llm_run(model=model, role=role.value, request=request) as ls_run:
            try:
                if output_format is None:
                    message = await client.messages.create(**common, **request)
                else:
                    message = await client.messages.parse(**common, output_format=output_format, **request)
            except pydantic.ValidationError as exc:
                raise StructuredOutputInvalid(
                    "The model's structured output did not match the schema"
                ) from exc
            except anthropic.APIError as exc:
                raise _map_api_error(exc) from exc

            usage = Usage.from_api(message.usage)
            record = CallRecord(
                role=role.value,
                model=model,
                stop_reason=message.stop_reason,
                usage=usage,
                cost_micro_usd=cost_micro_usd(price, usage),
            )
            finish_llm_run(ls_run, message, usage, record.cost_micro_usd)
        await meter.record(record, self.daily)
        logger.info(
            "model_call",
            extra={
                "role": role.value,
                "model": model,
                "stop_reason": message.stop_reason,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cache_read_tokens": usage.cache_read_input_tokens,
                "cache_write_tokens": usage.cache_creation_input_tokens,
                "cost_micro_usd": record.cost_micro_usd,
            },
        )
        return message, record

    def _finish(self, role: GraphRole, message: Any, record: CallRecord) -> ModelResponse:
        stop_reason = message.stop_reason or "end_turn"
        # stop_reason before content.
        if stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            raise ModelRefused(getattr(details, "category", None), getattr(details, "explanation", None))
        content = [block.to_dict(mode="json") for block in message.content]
        if stop_reason in ("max_tokens", "model_context_window_exceeded"):
            partial = "".join(str(b.get("text", "")) for b in content if b.get("type") == "text")
            raise OutputTruncated(stop_reason, partial)
        if stop_reason not in ("end_turn", "tool_use", "stop_sequence"):
            raise GatewayRequestError(f"Unexpected stop reason {stop_reason!r}")
        return ModelResponse(
            role=role,
            model=record.model,
            stop_reason=stop_reason,
            content=content,
            usage=record.usage,
            cost_micro_usd=record.cost_micro_usd,
        )


def _map_api_error(exc: anthropic.APIError) -> GatewayError:
    if isinstance(exc, anthropic.APITimeoutError):
        return GatewayUnavailable("The model call timed out")
    if isinstance(exc, anthropic.APIConnectionError):
        return GatewayUnavailable("Could not reach the model provider")
    if isinstance(exc, anthropic.RateLimitError):
        return GatewayRateLimited("The model provider is rate limiting this app")
    code = provider_error_code(exc)
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        # AI Gateway answers 403 `customer_verification_required` until the team has a card on file.
        return GatewayAuthError(
            "The model provider rejected the request (credentials or account verification)",
            status=exc.status_code,
            provider_code=code,
        )
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code == 402:
            return ProviderBudgetReached(
                "The AI Gateway budget or credit balance is used up", status=402, provider_code=code
            )
        if exc.status_code >= 500:
            return GatewayUnavailable(f"The model provider returned {exc.status_code}")
        return GatewayRequestError(f"The model provider rejected the request ({exc.status_code})")
    return GatewayError(type(exc).__name__)


_CODE = re.compile(r"^[a-z0-9_.-]{1,64}$")


def provider_error_code(exc: anthropic.APIError) -> str | None:
    """The short machine code in a provider error body (`error.code` or `error.type`), if it
    looks like one. Free text from the body is never kept: it could echo request content."""
    body = getattr(exc, "body", None)
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return None
    for key in ("code", "type"):
        value = error.get(key)
        if isinstance(value, str) and _CODE.match(value):
            return value
    return None


def credential_provider(settings: Settings) -> CredentialProvider:
    """AI Gateway credential: an API key if set, else the deployment's OIDC token. The OIDC token
    is read per call (from the request header Vercel adds, else the environment), because it is
    short-lived and rotates."""
    from agent_api.observability.context import vercel_oidc_token_var

    def provide() -> str | None:
        if settings.ai_gateway_api_key:
            return settings.ai_gateway_api_key.get_secret_value()
        header_token = vercel_oidc_token_var.get()
        if header_token:
            return header_token
        import os

        return os.environ.get("VERCEL_OIDC_TOKEN") or (
            settings.vercel_oidc_token.get_secret_value() if settings.vercel_oidc_token else None
        )

    return provide


# The SDK's own spans (children of `model.call` when a tracer provider is installed): metadata
# only, set here so ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE cannot put prompts into traces,
# and no trace headers sent to the provider.
SDK_TELEMETRY: Any = {"traces": {"enabled": True, "content_mode": "metadata_only"}, "propagation": False}


def build_client(settings: Settings, *, http_client: httpx2.AsyncClient | None = None) -> AsyncAnthropic:
    if settings.model_transport == "direct":
        key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
        return AsyncAnthropic(
            api_key=key,
            base_url=settings.anthropic_base_url,
            max_retries=settings.model_max_retries,
            http_client=http_client,
            open_telemetry=SDK_TELEMETRY,
        )
    # Gateway (and fake): the bearer token is attached per call, so a rotating OIDC token works.
    base_url = (
        "https://fake-model.invalid" if settings.model_transport == "fake" else settings.ai_gateway_base_url
    )
    # Passing a credential stops the SDK from picking up ANTHROPIC_API_KEY from the environment, so
    # an Anthropic key is never sent to the gateway. The placeholder is replaced per call.
    return AsyncAnthropic(
        auth_token="per-request",  # noqa: S106 - a placeholder, not a credential
        base_url=base_url,
        max_retries=settings.model_max_retries,
        http_client=http_client,
        open_telemetry=SDK_TELEMETRY,
    )


def _default_credential(settings: Settings) -> CredentialProvider:
    if settings.model_transport == "fake":
        return lambda: "fake-token"
    return credential_provider(settings)


def build_gateway(
    settings: Settings,
    daily: DailySpend,
    *,
    http_client: httpx2.AsyncClient | None = None,
    credential: CredentialProvider | None = None,
) -> ModelGateway:
    if settings.model_transport == "fake" and http_client is None:
        from agent_api.gateway.demo import demo_model

        http_client = demo_model().http_client()  # local runs answer with the demo model
    return ModelGateway(
        client=build_client(settings, http_client=http_client),
        transport=settings.model_transport,
        daily=daily,
        routes=build_routes(settings.model_routes),
        prices=build_prices(settings.model_prices),
        credential=credential or _default_credential(settings),
        preflight_count_tokens=settings.budget_preflight_count_tokens,
        max_retries=settings.model_max_retries,
    )


def request_body(request: Any) -> dict[str, Any]:
    """Helper for tests and the fake model: the JSON body of an outgoing request."""
    return dict(json.loads(request.content))
