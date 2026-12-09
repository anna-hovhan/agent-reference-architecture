"""Everything a graph invocation needs that must not be checkpointed: services, the caller,
the raw question (first invocation only), the PII vault, the run meter and the event writer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from agent_api.gateway.budget import RunMeter
from agent_api.guardrails.pii import PiiVault
from agent_api.security.principal import Principal

if TYPE_CHECKING:
    from agent_api.graph.deps import GraphDeps


@dataclass
class Invocation:
    deps: GraphDeps
    principal: Principal
    meter: RunMeter
    raw_question: str | None = None
    vault: PiiVault = field(default_factory=PiiVault)
    # The OpenTelemetry context of the run's `agent.run` span; node spans are its children.
    trace_context: Any = None
