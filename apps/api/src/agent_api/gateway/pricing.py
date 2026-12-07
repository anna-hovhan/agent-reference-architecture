"""Price table and cost accounting. Money is integer micro-USD throughout (1 USD = 1_000_000),
so budgets add up exactly and fit in a key-value counter.

Prices are USD per million tokens, so a token costs `price` micro-USD. Fractions round up per
call, so recorded cost never undercounts. Thinking tokens are billed as output tokens and are
included in `output_tokens`.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict

from agent_api.gateway.models import ModelKey

MICRO = 1_000_000


class Price(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: Decimal
    output: Decimal
    cache_write_5m: Decimal
    cache_read: Decimal
    # Prompts above this many input tokens are billed at the `long_*` prices (Haiku 5.5).
    long_context_threshold: int | None = None
    long_input: Decimal | None = None
    long_output: Decimal | None = None


# Claude API list prices, December 2026 (USD per million tokens). 5-minute cache writes are
# 1.25x input. Override with MODEL_PRICES when the price list changes.
DEFAULT_PRICES: dict[ModelKey, Price] = {
    ModelKey.OPUS: Price(
        input=Decimal("4"), output=Decimal("20"), cache_write_5m=Decimal("5"), cache_read=Decimal("0.20")
    ),
    ModelKey.SONNET: Price(
        input=Decimal("2"), output=Decimal("10"), cache_write_5m=Decimal("2.5"), cache_read=Decimal("0.10")
    ),
    ModelKey.HAIKU: Price(
        input=Decimal("0.10"),
        output=Decimal("0.50"),
        cache_write_5m=Decimal("0.125"),
        cache_read=Decimal("0.01"),
        long_context_threshold=100_000,
        long_input=Decimal("0.50"),
        long_output=Decimal("2.50"),
    ),
}


def build_prices(overrides: dict[str, dict[str, Any]]) -> dict[ModelKey, Price]:
    prices = dict(DEFAULT_PRICES)
    for name, change in overrides.items():
        key = ModelKey(name)
        prices[key] = Price.model_validate({**prices[key].model_dump(), **change})
    return prices


class Usage(BaseModel):
    """Token counts of one response, as the API reports them."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    @property
    def prompt_tokens(self) -> int:
        return self.input_tokens + self.cache_creation_input_tokens + self.cache_read_input_tokens

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.output_tokens

    @classmethod
    def from_api(cls, usage: Any) -> Usage:
        def number(name: str) -> int:
            value = getattr(usage, name, None)
            return int(value) if value else 0

        return cls(
            input_tokens=number("input_tokens"),
            output_tokens=number("output_tokens"),
            cache_creation_input_tokens=number("cache_creation_input_tokens"),
            cache_read_input_tokens=number("cache_read_input_tokens"),
        )


def _rates(price: Price, prompt_tokens: int) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """(input, output, cache write, cache read) rates for a prompt of this size."""
    if price.long_context_threshold is not None and prompt_tokens > price.long_context_threshold:
        long_input = price.long_input or price.input
        factor = long_input / price.input
        return (
            long_input,
            price.long_output or price.output,
            price.cache_write_5m * factor,
            price.cache_read * factor,
        )
    return price.input, price.output, price.cache_write_5m, price.cache_read


def cost_micro_usd(price: Price, usage: Usage) -> int:
    rate_in, rate_out, rate_write, rate_read = _rates(price, usage.prompt_tokens)
    total = (
        usage.input_tokens * rate_in
        + usage.output_tokens * rate_out
        + usage.cache_creation_input_tokens * rate_write
        + usage.cache_read_input_tokens * rate_read
    )
    return math.ceil(total)


def worst_case_micro_usd(price: Price, prompt_tokens: int, max_tokens: int, *, caching: bool) -> int:
    """Upper bound for a call before it is made: every prompt token at the higher of the input and
    cache-write rates, and the full output cap."""
    rate_in, rate_out, rate_write, _ = _rates(price, prompt_tokens)
    rate_prompt = max(rate_in, rate_write) if caching else rate_in
    return math.ceil(prompt_tokens * rate_prompt + max_tokens * rate_out)


def usd_to_micro(value: str | Decimal) -> int:
    return int(Decimal(value) * MICRO)


def micro_to_usd(value: int) -> str:
    return f"{Decimal(value) / MICRO:.6f}"
