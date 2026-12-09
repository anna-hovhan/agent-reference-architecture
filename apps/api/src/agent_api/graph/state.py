"""Graph state: plain, JSON-serializable data only, because the checkpointer stores it.

It holds redacted text only. The raw question and the PII vault live in the per-invocation
context (`graph.context.Invocation`), which is never checkpointed.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

Route = Literal["direct", "planned"]
RunStatus = Literal["running", "awaiting_approval", "completed", "stopped", "blocked"]


class Action(TypedDict):
    call_id: str
    tool: str
    args: dict[str, Any]
    decision: Literal["allow", "deny", "needs_approval"]
    reason: str
    approval_id: str | None
    approval_status: str | None
    result_status: str | None
    result: dict[str, Any] | None
    # Why an executed action did not succeed, in the backend's words (a refund over what is left
    # on the order, for one). Checkpoints written before this key existed do not have it.
    result_reason: NotRequired[str | None]


class RunState(TypedDict, total=False):
    run_id: str
    user_id: str
    role: str
    question: str
    input_verdict: dict[str, Any]
    route: Route
    plan: dict[str, Any] | None
    evidence: dict[str, dict[str, str]]
    research_messages: list[dict[str, Any]]
    tool_calls: int
    actions: list[Action]
    draft: dict[str, Any] | None
    verdict: dict[str, Any] | None
    revisions: int
    revise: bool
    feedback: str | None
    final: dict[str, Any] | None
    usage: dict[str, Any]
    status: RunStatus
    stop_reason: str | None
    cached: bool
