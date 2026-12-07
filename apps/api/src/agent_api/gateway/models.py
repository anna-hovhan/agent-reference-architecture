"""Model catalogue and routing table: which model, effort and output cap each graph role uses.

Model ids differ per transport: AI Gateway lists `anthropic/claude-opus-5.5` (dots), the
Anthropic API uses `claude-opus-5-5` (hyphens). Both are kept here so a transport switch never
sends the wrong id.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Transport = Literal["gateway", "direct", "fake"]
Effort = Literal["low", "medium", "high", "xhigh", "max"]


class ModelKey(StrEnum):
    OPUS = "opus"
    SONNET = "sonnet"
    HAIKU = "haiku"


MODEL_IDS: dict[ModelKey, dict[str, str]] = {
    ModelKey.OPUS: {"gateway": "anthropic/claude-opus-5.5", "direct": "claude-opus-5-5"},
    ModelKey.SONNET: {"gateway": "anthropic/claude-sonnet-5.5", "direct": "claude-sonnet-5-5"},
    ModelKey.HAIKU: {"gateway": "anthropic/claude-haiku-5.5", "direct": "claude-haiku-5-5"},
}


def model_id(key: ModelKey, transport: Transport) -> str:
    # The fake model answers to the first-party ids, so tests see the ids the API would get.
    return MODEL_IDS[key]["direct" if transport == "fake" else transport]


class GraphRole(StrEnum):
    """Every place in the graph that calls a model."""

    INPUT_SCREEN = "input_screen"  # injection classifier on user input and retrieved chunks
    TRIAGE = "triage"
    PLANNER = "planner"
    RESEARCH = "research"
    VALIDATOR = "validator"
    GROUNDING = "grounding"


class Route(BaseModel):
    model_config = ConfigDict(frozen=True)

    model: ModelKey
    effort: Effort
    # Generous at first: thinking tokens count toward max_tokens on current models. Tighten from
    # measured usage (the eval suite reports it), not by guess.
    max_tokens: int = Field(gt=0, le=128_000)


DEFAULT_ROUTES: dict[GraphRole, Route] = {
    GraphRole.INPUT_SCREEN: Route(model=ModelKey.HAIKU, effort="low", max_tokens=2_000),
    GraphRole.TRIAGE: Route(model=ModelKey.HAIKU, effort="low", max_tokens=2_000),
    GraphRole.PLANNER: Route(model=ModelKey.OPUS, effort="medium", max_tokens=16_000),
    GraphRole.RESEARCH: Route(model=ModelKey.SONNET, effort="medium", max_tokens=16_000),
    GraphRole.VALIDATOR: Route(model=ModelKey.OPUS, effort="medium", max_tokens=8_000),
    GraphRole.GROUNDING: Route(model=ModelKey.SONNET, effort="low", max_tokens=8_000),
}


def build_routes(overrides: dict[str, dict[str, Any]]) -> dict[GraphRole, Route]:
    """Apply settings overrides; unknown roles or fields fail loudly at startup."""
    routes = dict(DEFAULT_ROUTES)
    for name, change in overrides.items():
        role = GraphRole(name)
        routes[role] = Route.model_validate({**routes[role].model_dump(), **change})
    return routes
