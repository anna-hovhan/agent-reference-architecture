"""Tool registry: each tool's schema, handler and its row of the autonomy policy table.

| Tool                    | Kind                 | Minimum role | Approval                         |
|-------------------------|----------------------|--------------|----------------------------------|
| search_knowledge_base   | read                 | viewer       | never                            |
| get_customer, get_order | read, personal data  | agent        | never (fields masked by role)    |
| create_ticket           | write, low risk      | agent        | never                            |
| issue_refund            | write, money         | agent        | above the threshold              |
| close_account           | write, irreversible  | agent        | always                           |

The model can propose a call; `tools.policy.authorize_action` decides, in code.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel

from agent_api.security.rbac import Role

if TYPE_CHECKING:
    from agent_api.tools.executor import ToolContext

Kind = Literal["read", "write"]
Risk = Literal["read", "personal_data", "low", "money", "irreversible"]


class ToolInput(BaseModel):
    """Base for tool inputs: unknown fields are refused (additionalProperties: false)."""

    model_config = {"extra": "forbid"}

    # Fields that may carry a PII placeholder (`[EMAIL_1]`) to resolve through the run's vault
    # right before the handler runs. Every other field keeps the redacted text.
    resolvable_fields: ClassVar[tuple[str, ...]] = ()


# Returns a reason when the call needs a human approver, None when it does not.
ApprovalRule = Callable[[BaseModel, Decimal], str | None]
Handler = Callable[[BaseModel, "ToolContext"], Awaitable[dict[str, Any]]]


def never(_: BaseModel, __: Decimal) -> str | None:
    return None


def always(reason: str) -> ApprovalRule:
    return lambda _args, _threshold: reason


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[ToolInput]
    kind: Kind
    risk: Risk
    min_role: Role
    approval: ApprovalRule
    handler: Handler

    def definition(self) -> dict[str, Any]:
        """Claude tool definition with a strict input schema."""
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema["additionalProperties"] = False
        schema["required"] = sorted(schema.get("properties", {}))
        return {"name": self.name, "description": self.description, "input_schema": schema, "strict": True}


class ToolRegistry:
    def __init__(self, specs: list[ToolSpec]) -> None:
        self._specs = {spec.name: spec for spec in specs}

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def all(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def definitions_for(self, role: Role, *, kind: Kind | None = None) -> list[dict[str, Any]]:
        """Only the tools this role may call are shown to the model (the gate still checks)."""
        return [
            spec.definition()
            for spec in sorted(self._specs.values(), key=lambda s: s.name)
            if role.at_least(spec.min_role) and (kind is None or spec.kind == kind)
        ]
