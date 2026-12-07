"""The tool gate: `authorize_action(principal, tool, args)` -> allow, deny or needs_approval.

It runs twice for every write: when the graph decides what to do with a proposed action, and
again inside the executor right before the handler runs. A route or node that forgets the first
check still cannot run a tool the caller's role does not allow.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from agent_api.security.principal import Principal
from agent_api.tools.registry import ToolRegistry, ToolSpec

Outcome = Literal["allow", "deny", "needs_approval"]


@dataclass(frozen=True, slots=True)
class Decision:
    outcome: Outcome
    reason: str
    tool: str
    args: BaseModel | None = None

    @property
    def allowed(self) -> bool:
        return self.outcome == "allow"


def authorize_action(
    principal: Principal,
    tool: str,
    args: dict[str, Any],
    *,
    registry: ToolRegistry,
    refund_threshold: Decimal,
) -> Decision:
    spec: ToolSpec | None = registry.get(tool)
    if spec is None:
        return Decision("deny", "unknown_tool", tool)
    if not principal.role.at_least(spec.min_role):
        return Decision("deny", f"role_{principal.role.value}_below_{spec.min_role.value}", tool)
    try:
        parsed = spec.input_model.model_validate(args)
    except ValidationError:
        return Decision("deny", "invalid_arguments", tool)
    approval = spec.approval(parsed, refund_threshold)
    if approval is not None:
        return Decision("needs_approval", approval, tool, parsed)
    return Decision("allow", "policy_allows", tool, parsed)
