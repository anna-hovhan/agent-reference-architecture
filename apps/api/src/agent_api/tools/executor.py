"""Runs tool calls behind the gate, with idempotency for writes and an audit entry for each.

For a write:
1. `authorize_action` again (the tool gate). `needs_approval` requires an `ApprovalGrant` for
   exactly this run, tool and arguments, decided by someone other than the requester.
2. The idempotency key (run id + tool call id, stable across resumes) is claimed in the
   key-value store with SET NX. If it was already claimed, the stored result is returned and the
   handler does not run again.
3. The handler runs; its result is stored under the key; an audit entry is written.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

from agent_api.audit.log import AuditEntry, AuditLog
from agent_api.domain.backend import BackendError, SupportBackend
from agent_api.guardrails.pii import PiiVault
from agent_api.observability.tracing import span
from agent_api.rag.retrieval import RetrievedChunk, Retriever
from agent_api.security.principal import Principal
from agent_api.storage.kv import KeyValueStore
from agent_api.tools.policy import authorize_action
from agent_api.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

Status = Literal["ok", "denied", "needs_approval", "error", "replayed", "in_progress"]


def args_digest(tool: str, args: dict[str, Any]) -> str:
    canonical = json.dumps({"tool": tool, "args": args}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    """A decided approval, as phase 5's approval store hands it to the executor."""

    approval_id: str
    run_id: str
    tool: str
    args_digest: str
    requester_id: str
    approver_id: str
    status: Literal["approved", "rejected", "expired", "pending"]


@dataclass
class ToolContext:
    principal: Principal
    run_id: str
    backend: SupportBackend
    retriever: Retriever
    vault: PiiVault | None
    top_k: int = 4
    # Set by the executor before a write handler runs; the backend uses it as its own key.
    idempotency_key: str | None = None
    # Chunks retrieved in this invocation, by id: the output guard's citation allow-list.
    retrieved: dict[str, RetrievedChunk] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolResult:
    status: Status
    tool: str
    content: dict[str, Any]
    reason: str | None = None

    def for_model(self) -> str:
        return json.dumps({"status": self.status, "reason": self.reason, **self.content}, default=str)


class ToolExecutor:
    def __init__(
        self,
        *,
        registry: ToolRegistry,
        kv: KeyValueStore,
        audit: AuditLog,
        refund_threshold: Decimal,
        idempotency_ttl_seconds: int = 7 * 86_400,
    ) -> None:
        self.registry = registry
        self._kv = kv
        self._audit = audit
        self._threshold = refund_threshold
        self._ttl = idempotency_ttl_seconds

    async def _record(self, ctx: ToolContext, event: str, detail: dict[str, Any]) -> None:
        await self._audit.append(
            AuditEntry(
                run_id=ctx.run_id,
                actor_id=ctx.principal.user_id,
                actor_role=ctx.principal.role.value,
                event=event,
                detail=detail,
            )
        )

    async def execute(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        ctx: ToolContext,
        call_id: str,
        grant: ApprovalGrant | None = None,
    ) -> ToolResult:
        spec = self.registry.get(tool)
        with span(
            "tool.call",
            **{
                "agent.run_id": ctx.run_id,
                "agent.tool": tool,
                "agent.tool_kind": spec.kind if spec else None,
                "enduser.role": ctx.principal.role.value,
                "agent.approval_id": grant.approval_id if grant else None,
            },
        ) as current:
            result = await self._execute(tool, args, ctx=ctx, call_id=call_id, grant=grant)
            current.set_attribute("agent.tool_status", result.status)
            return result

    async def _execute(
        self,
        tool: str,
        args: dict[str, Any],
        *,
        ctx: ToolContext,
        call_id: str,
        grant: ApprovalGrant | None,
    ) -> ToolResult:
        decision = authorize_action(
            ctx.principal, tool, args, registry=self.registry, refund_threshold=self._threshold
        )
        if decision.outcome == "deny":
            await self._record(ctx, "tool_denied", {"tool": tool, "reason": decision.reason, "args": args})
            return ToolResult("denied", tool, {}, decision.reason)
        if decision.outcome == "needs_approval":
            problem = self._check_grant(grant, ctx, tool, args)
            if problem is not None:
                await self._record(ctx, "tool_blocked", {"tool": tool, "reason": problem, "args": args})
                return ToolResult("needs_approval", tool, {}, problem)
        spec = self.registry.get(tool)
        if spec is None or decision.args is None:  # authorize_action allowed it, so both exist
            raise RuntimeError("tool gate allowed an unknown tool")
        resolved = self._resolve_placeholders(decision.args, ctx.vault)

        if spec.kind == "read":
            try:
                content = await spec.handler(resolved, ctx)
            except BackendError as exc:
                return ToolResult("error", tool, {}, str(exc))
            await self._record(ctx, "tool_read", {"tool": tool, "args": args})
            return ToolResult("ok", tool, content)

        key = f"idem:{ctx.run_id}:{call_id}"
        if not await self._kv.set(key, "pending", ttl_seconds=self._ttl, only_if_absent=True):
            stored = await self._kv.get(key)
            if stored is None or stored == "pending":
                return ToolResult("in_progress", tool, {}, "this action is already being processed")
            await self._record(ctx, "tool_replayed", {"tool": tool, "call_id": call_id})
            return ToolResult("replayed", tool, json.loads(stored))
        ctx.idempotency_key = key
        try:
            content = await spec.handler(resolved, ctx)
        except BackendError as exc:
            await self._kv.delete(key)  # the backend refused before acting: a retry may run
            await self._record(ctx, "tool_failed", {"tool": tool, "reason": str(exc), "args": args})
            return ToolResult("error", tool, {}, str(exc))
        except BaseException:
            await self._kv.delete(key)
            raise
        finally:
            ctx.idempotency_key = None
        await self._kv.set(key, json.dumps(content, default=str), ttl_seconds=self._ttl)
        await self._record(
            ctx,
            "tool_executed",
            {
                "tool": tool,
                "args": args,
                "call_id": call_id,
                "approval_id": grant.approval_id if grant else None,
                "result": content,
            },
        )
        return ToolResult("ok", tool, content)

    def _check_grant(
        self, grant: ApprovalGrant | None, ctx: ToolContext, tool: str, args: dict[str, Any]
    ) -> str | None:
        if grant is None:
            return "approval_required"
        if grant.status != "approved":
            return f"approval_{grant.status}"
        if grant.run_id != ctx.run_id or grant.tool != tool or grant.args_digest != args_digest(tool, args):
            return "approval_does_not_match_action"
        if grant.approver_id == grant.requester_id or grant.approver_id == ctx.principal.user_id:
            return "approver_is_requester"
        if grant.requester_id != ctx.principal.user_id:
            return "approval_for_another_requester"
        return None

    @staticmethod
    def _resolve_placeholders(args: BaseModel, vault: PiiVault | None) -> BaseModel:
        if vault is None:
            return args
        allowed = getattr(type(args), "resolvable_fields", ())
        updates = {
            name: vault.restore(value)
            for name, value in args.model_dump().items()
            if name in allowed and isinstance(value, str)
        }
        return args.model_copy(update=updates) if updates else args
