"""ModelGateway against the scripted fake transport: the real SDK client builds every request
and parses every response."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from pydantic import BaseModel

from agent_api.gateway import fake as replies
from agent_api.gateway.budget import DailySpend
from agent_api.gateway.errors import (
    BudgetExceeded,
    DeadlineExceeded,
    GatewayAuthError,
    GatewayRateLimited,
    GatewayRequestError,
    GatewayUnavailable,
    ModelRefused,
    OutputTruncated,
    ProviderBudgetReached,
    StructuredOutputInvalid,
)
from agent_api.gateway.fake import FakeModel
from agent_api.gateway.models import DEFAULT_ROUTES, GraphRole, ModelKey, build_routes
from agent_api.gateway.pricing import DEFAULT_PRICES, Price, Usage, cost_micro_usd, worst_case_micro_usd
from agent_api.storage.kv import InMemoryKeyValueStore
from tests.support.gateway import USER, make_gateway, make_meter

SYSTEM = "You are the Support Ops Copilot. Answer from the knowledge base and cite chunk ids."
TOOLS = [
    {
        "name": "search_knowledge_base",
        "description": "Search policy documents",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        "strict": True,
    }
]


# --- routing ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "direct_id", "gateway_id"),
    [
        (GraphRole.TRIAGE, "claude-haiku-5-5", "anthropic/claude-haiku-5.5"),
        (GraphRole.INPUT_SCREEN, "claude-haiku-5-5", "anthropic/claude-haiku-5.5"),
        (GraphRole.PLANNER, "claude-opus-5-5", "anthropic/claude-opus-5.5"),
        (GraphRole.RESEARCH, "claude-sonnet-5-5", "anthropic/claude-sonnet-5.5"),
        (GraphRole.VALIDATOR, "claude-opus-5-5", "anthropic/claude-opus-5.5"),
    ],
)
async def test_routing_per_transport(role: GraphRole, direct_id: str, gateway_id: str) -> None:
    for transport, expected in (("direct", direct_id), ("gateway", gateway_id)):
        fake = FakeModel().add(replies.text("ok"))
        extra = {"anthropic_api_key": "test-direct-key"} if transport == "direct" else {}
        gateway = make_gateway(
            fake, model_transport=transport, credential=lambda: "test-gateway-key", **extra
        )
        await gateway.create(role, meter=make_meter(), system=SYSTEM, messages=USER)
        body = fake.requests[0].body
        route = DEFAULT_ROUTES[role]
        assert body["model"] == expected
        assert body["max_tokens"] == route.max_tokens
        assert body["output_config"] == {"effort": route.effort}
        assert body["thinking"] == {"type": "adaptive"}
        for forbidden in ("temperature", "top_p", "top_k", "tool_choice"):
            assert forbidden not in body
        await gateway.aclose()


async def test_gateway_transport_sends_bearer_and_never_an_anthropic_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    fake = FakeModel().add(replies.text("ok"))
    gateway = make_gateway(fake, model_transport="gateway", credential=lambda: "gw-token-1")
    await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)
    headers = fake.requests[0].headers
    assert headers["authorization"] == "Bearer gw-token-1"
    assert "must-not-leak" not in json.dumps(headers)


async def test_gateway_without_credential_fails_before_sending() -> None:
    fake = FakeModel().add(replies.text("ok"))
    gateway = make_gateway(fake, model_transport="gateway", credential=lambda: None)
    with pytest.raises(GatewayAuthError):
        await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)
    assert fake.requests == []


async def test_oidc_token_from_request_header(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_api.config import Settings
    from agent_api.gateway.gateway import credential_provider
    from agent_api.observability.context import vercel_oidc_token_var

    monkeypatch.delenv("VERCEL_OIDC_TOKEN", raising=False)
    provide = credential_provider(Settings(app_env="test"))
    assert provide() is None
    token = vercel_oidc_token_var.set("oidc-from-header")
    try:
        assert provide() == "oidc-from-header"
    finally:
        vercel_oidc_token_var.reset(token)
    monkeypatch.setenv("VERCEL_OIDC_TOKEN", "oidc-from-env")
    assert provide() == "oidc-from-env"
    assert credential_provider(Settings(app_env="test", ai_gateway_api_key="gw-key"))() == "gw-key"


def test_route_overrides() -> None:
    routes = build_routes({"research": {"model": "opus", "effort": "high"}})
    assert routes[GraphRole.RESEARCH].model is ModelKey.OPUS
    assert routes[GraphRole.RESEARCH].effort == "high"
    assert routes[GraphRole.RESEARCH].max_tokens == DEFAULT_ROUTES[GraphRole.RESEARCH].max_tokens
    with pytest.raises(ValueError, match="nonexistent"):
        build_routes({"nonexistent": {"model": "opus"}})
    with pytest.raises(ValueError, match="effort"):
        build_routes({"triage": {"effort": "extreme"}})


# --- cost math --------------------------------------------------------------------------------


def test_cost_math_with_cache_reads_and_writes() -> None:
    usage = Usage(
        input_tokens=1_000,
        output_tokens=2_000,
        cache_creation_input_tokens=10_000,
        cache_read_input_tokens=50_000,
    )
    # Opus 5.5: 1000*4 + 2000*20 + 10000*5 + 50000*0.20 micro-USD
    assert cost_micro_usd(DEFAULT_PRICES[ModelKey.OPUS], usage) == 4_000 + 40_000 + 50_000 + 10_000
    assert cost_micro_usd(DEFAULT_PRICES[ModelKey.SONNET], usage) == 2_000 + 20_000 + 25_000 + 5_000


def test_cost_rounds_up_to_a_whole_micro_usd() -> None:
    assert cost_micro_usd(DEFAULT_PRICES[ModelKey.HAIKU], Usage(input_tokens=1)) == 1
    assert cost_micro_usd(DEFAULT_PRICES[ModelKey.HAIKU], Usage(input_tokens=15, output_tokens=1)) == 2


def test_haiku_long_context_prices() -> None:
    price = DEFAULT_PRICES[ModelKey.HAIKU]
    short = Usage(input_tokens=100_000, output_tokens=1_000)
    long = Usage(input_tokens=100_001, output_tokens=1_000)
    assert cost_micro_usd(price, short) == 10_000 + 500
    assert cost_micro_usd(price, long) == 50_001 + 2_500


def test_worst_case_estimate_is_an_upper_bound() -> None:
    price = DEFAULT_PRICES[ModelKey.OPUS]
    estimate = worst_case_micro_usd(price, 10_000, 4_000, caching=True)
    assert estimate == 10_000 * 5 + 4_000 * 20
    for usage in (
        Usage(input_tokens=10_000, output_tokens=4_000),
        Usage(cache_creation_input_tokens=10_000, output_tokens=4_000),
        Usage(cache_read_input_tokens=9_000, input_tokens=1_000, output_tokens=4_000),
    ):
        assert cost_micro_usd(price, usage) <= estimate


def test_price_overrides() -> None:
    from agent_api.gateway.pricing import build_prices

    prices = build_prices({"opus": {"input": "3.5"}})
    assert prices[ModelKey.OPUS].input == Decimal("3.5")
    assert prices[ModelKey.OPUS].output == Price.model_validate(DEFAULT_PRICES[ModelKey.OPUS]).output


async def test_usage_is_recorded_per_call() -> None:
    fake = FakeModel().add(replies.text("a", usage={"output_tokens": 100}), replies.text("b"))
    kv = InMemoryKeyValueStore()
    gateway = make_gateway(fake, kv=kv)
    meter = make_meter()
    first = await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    await gateway.create(GraphRole.TRIAGE, meter=meter, system=SYSTEM, messages=USER)
    assert [c.role for c in meter.usage.calls] == ["research", "triage"]
    assert first.usage.output_tokens == 100
    assert meter.usage.cost_micro_usd == sum(c.cost_micro_usd for c in meter.usage.calls)
    assert meter.usage.tokens == sum(c.usage.total_tokens for c in meter.usage.calls)
    assert await DailySpend(kv).spent("user_agent_1") == meter.usage.cost_micro_usd


# --- budgets ----------------------------------------------------------------------------------


async def test_run_token_budget_stops_before_the_call() -> None:
    fake = FakeModel().add(replies.text("never sent"))
    gateway = make_gateway(fake)
    with pytest.raises(BudgetExceeded) as caught:
        await gateway.create(
            GraphRole.RESEARCH, meter=make_meter(max_tokens=10_000), system=SYSTEM, messages=USER
        )
    assert caught.value.limit == "run_tokens"
    assert caught.value.reason == "budget_exceeded"
    assert fake.requests == []


async def test_run_usd_budget_stops_before_the_call() -> None:
    fake = FakeModel().add(replies.text("never sent"))
    gateway = make_gateway(fake)
    # Opus planner cap 16k output tokens = 0.32 USD worst case.
    with pytest.raises(BudgetExceeded) as caught:
        await gateway.create(
            GraphRole.PLANNER, meter=make_meter(max_usd="0.30"), system=SYSTEM, messages=USER
        )
    assert caught.value.limit == "run_usd"
    assert fake.requests == []


async def test_run_budget_is_cumulative() -> None:
    fake = FakeModel().add(*(replies.text("x", usage={"output_tokens": 8_000}) for _ in range(5)))
    gateway = make_gateway(fake)
    # Each research call reserves its worst case (16k output tokens at 10 USD/MTok = 0.16 USD)
    # and actually costs about 0.08. With 0.30: call 1 (0.30 left), call 2 (0.22 left), then stop.
    meter = make_meter(max_usd="0.30")
    await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    with pytest.raises(BudgetExceeded):
        await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    assert len(fake.requests) == 2
    assert meter.usage.cost_micro_usd <= 300_000


async def test_user_daily_budget_spans_runs() -> None:
    kv = InMemoryKeyValueStore()
    fake = FakeModel().add(*(replies.text("x", usage={"output_tokens": 5_000}) for _ in range(5)))
    gateway = make_gateway(fake, kv=kv)
    await gateway.create(GraphRole.RESEARCH, meter=make_meter(daily_usd="0.20"), system=SYSTEM, messages=USER)
    with pytest.raises(BudgetExceeded) as caught:
        await gateway.create(
            GraphRole.RESEARCH, meter=make_meter(daily_usd="0.20"), system=SYSTEM, messages=USER
        )
    assert caught.value.limit == "user_daily_usd"
    # Another user has their own allowance.
    await gateway.create(
        GraphRole.RESEARCH, meter=make_meter(user_id="other", daily_usd="0.20"), system=SYSTEM, messages=USER
    )


async def test_daily_spend_resets_next_utc_day() -> None:
    now = [1_796_600_000.0]
    daily = DailySpend(InMemoryKeyValueStore(), clock=lambda: now[0])
    await daily.add("u", 500)
    assert await daily.spent("u") == 500
    now[0] += 86_400
    assert await daily.spent("u") == 0


async def test_deadline_stops_before_the_call() -> None:
    fake = FakeModel().add(replies.text("never sent"))
    gateway = make_gateway(fake)
    with pytest.raises(DeadlineExceeded) as caught:
        await gateway.create(
            GraphRole.TRIAGE, meter=make_meter(deadline_seconds=1), system=SYSTEM, messages=USER
        )
    assert caught.value.reason == "deadline_exceeded"
    assert fake.requests == []


async def test_preflight_uses_the_count_tokens_api() -> None:
    fake = FakeModel().add(replies.text("ok"))
    gateway = make_gateway(fake)
    await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)
    assert len(fake.count_requests) == 1
    assert fake.count_requests[0].body["messages"] == USER


async def test_count_tokens_failure_falls_back_to_output_only_check() -> None:
    class NoCounting(FakeModel):
        def _handle(self, request):  # type: ignore[no-untyped-def]
            if request.url.path.endswith("/count_tokens"):
                return self._error_response(404, "not_found_error", "no counting here")
            return super()._handle(request)

    fake = NoCounting().add(replies.text("ok"))
    gateway = make_gateway(fake)
    response = await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)
    assert response.text == "ok"


# --- stop reasons and errors ------------------------------------------------------------------


async def test_refusal_is_typed_and_still_billed() -> None:
    fake = FakeModel().add(replies.refusal("cyber", "Declined."))
    gateway = make_gateway(fake)
    meter = make_meter()
    with pytest.raises(ModelRefused) as caught:
        await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    assert caught.value.category == "cyber"
    assert meter.usage.calls[0].stop_reason == "refusal"
    assert meter.usage.cost_micro_usd > 0


@pytest.mark.parametrize("stop_reason", ["max_tokens", "model_context_window_exceeded"])
async def test_truncation_is_typed_with_partial_text(stop_reason: str) -> None:
    fake = FakeModel().add(replies.truncated("Refunds take", stop_reason))
    gateway = make_gateway(fake)
    meter = make_meter()
    with pytest.raises(OutputTruncated) as caught:
        await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER)
    assert caught.value.partial_text == "Refunds take"
    assert meter.usage.calls[0].stop_reason == stop_reason


async def test_tool_use_round_trip_passes_blocks_back_unchanged() -> None:
    fake = FakeModel().add(
        replies.tool_use("search_knowledge_base", {"query": "refund window"}, preamble="Checking."),
        replies.text("Refunds take 5 business days [doc-1#0]."),
    )
    gateway = make_gateway(fake)
    meter = make_meter()
    first = await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER, tools=TOOLS)
    assert first.stop_reason == "tool_use"
    assert [b["type"] for b in first.content] == ["thinking", "text", "tool_use"]
    call = first.tool_uses[0]
    messages = [
        *USER,
        first.as_assistant_message(),
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": call["id"], "content": "5 days"}],
        },
    ]
    json.dumps(messages)  # state must be serializable: plain dicts only
    second = await gateway.create(
        GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=messages, tools=TOOLS
    )
    assert second.stop_reason == "end_turn"
    assert "5 business days" in second.text


async def test_modified_blocks_are_rejected_like_the_api_does() -> None:
    fake = FakeModel().add(replies.tool_use("search_knowledge_base", {"query": "x"}), replies.text("unused"))
    gateway = make_gateway(fake)
    meter = make_meter()
    first = await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER, tools=TOOLS)
    tampered = [dict(b) for b in first.content]
    tampered[-1] = {**tampered[-1], "input": {"query": "changed"}}
    messages = [
        *USER,
        {"role": "assistant", "content": tampered},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": tampered[-1]["id"], "content": "r"}],
        },
    ]
    with pytest.raises(GatewayRequestError):
        await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=messages, tools=TOOLS)


@pytest.mark.parametrize(
    ("status", "error_type", "expected"),
    [
        (429, "rate_limit_error", GatewayRateLimited),
        (402, "billing_error", ProviderBudgetReached),
        (529, "overloaded_error", GatewayUnavailable),
        (500, "api_error", GatewayUnavailable),
        (401, "authentication_error", GatewayAuthError),
        (400, "invalid_request_error", GatewayRequestError),
    ],
)
async def test_api_errors_are_typed(status: int, error_type: str, expected: type[Exception]) -> None:
    fake = FakeModel().add(replies.error(status, error_type))
    gateway = make_gateway(fake)
    with pytest.raises(expected):
        await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)


async def test_the_sdk_does_the_retrying() -> None:
    fake = FakeModel().add(replies.error(529, "overloaded_error"), replies.text("second try"))
    gateway = make_gateway(fake, model_max_retries=1)
    response = await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=USER)
    assert response.text == "second try"
    assert len(fake.requests) == 2


async def test_rule_violations_are_rejected_by_the_fake() -> None:
    """The fake enforces the API's rules, so a regression in request building fails loudly."""
    fake = FakeModel().add(replies.text("unused"))
    gateway = make_gateway(fake)
    prefill = [*USER, {"role": "assistant", "content": "Sure, the answer is"}]
    with pytest.raises(GatewayRequestError):
        await gateway.create(GraphRole.TRIAGE, meter=make_meter(), system=SYSTEM, messages=prefill)


# --- prompt caching ---------------------------------------------------------------------------


async def test_stable_prefix_is_byte_identical_and_read_from_cache() -> None:
    fake = FakeModel().add(replies.text("one"), replies.text("two"))
    gateway = make_gateway(fake)
    meter = make_meter()
    await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=USER, tools=TOOLS)
    other = [{"role": "user", "content": "And for damaged items?"}]
    await gateway.create(GraphRole.RESEARCH, meter=meter, system=SYSTEM, messages=other, tools=TOOLS)
    first, second = fake.requests
    assert first.prefix_bytes == second.prefix_bytes
    assert first.body["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert meter.usage.calls[0].usage.cache_creation_input_tokens > 0
    assert (
        meter.usage.calls[1].usage.cache_read_input_tokens
        == meter.usage.calls[0].usage.cache_creation_input_tokens
    )
    assert meter.usage.calls[1].usage.cache_creation_input_tokens == 0


# --- structured output ------------------------------------------------------------------------


class Triage(BaseModel):
    route: str
    reason: str


async def test_structured_output_through_the_parse_helper() -> None:
    fake = FakeModel().add(replies.json_output({"route": "direct", "reason": "single policy question"}))
    gateway = make_gateway(fake)
    result = await gateway.parse(GraphRole.TRIAGE, Triage, meter=make_meter(), system=SYSTEM, messages=USER)
    assert result.output == Triage(route="direct", reason="single policy question")
    output_config = fake.requests[0].body["output_config"]
    assert output_config["effort"] == "low"
    assert output_config["format"]["type"] == "json_schema"
    assert set(output_config["format"]["schema"]["properties"]) == {"route", "reason"}


async def test_structured_output_that_does_not_validate() -> None:
    fake = FakeModel().add(replies.json_output({"route": "direct"}))
    gateway = make_gateway(fake)
    with pytest.raises(StructuredOutputInvalid):
        await gateway.parse(GraphRole.TRIAGE, Triage, meter=make_meter(), system=SYSTEM, messages=USER)


async def test_structured_output_refusal_is_read_before_content() -> None:
    fake = FakeModel().add(replies.refusal())
    gateway = make_gateway(fake)
    with pytest.raises(ModelRefused):
        await gateway.parse(GraphRole.TRIAGE, Triage, meter=make_meter(), system=SYSTEM, messages=USER)
