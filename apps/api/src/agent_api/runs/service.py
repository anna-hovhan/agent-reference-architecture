"""Starting, resuming and reading runs. One graph invocation per request; the checkpointer
carries a run across requests and function instances.

Every way an invocation can end (the graph finishes, waits for approval, hits the recursion
limit, outlives the deadline backstop, or fails) produces a final SSE event and a recorded
reason. Nothing reaches the client as an unhandled exception.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

from langgraph.errors import GraphRecursionError
from langgraph.types import Command
from opentelemetry import trace

from agent_api.audit.log import AuditEntry
from agent_api.gateway.budget import RunMeter, RunUsage
from agent_api.graph.context import Invocation
from agent_api.observability.context import request_id_var, run_id_var
from agent_api.observability.tracing import set_error, tracer
from agent_api.runs.index import RunRef
from agent_api.security.principal import Principal
from agent_api.security.rbac import Role
from agent_api.services import AppServices

logger = logging.getLogger(__name__)

# Time the backstop leaves after the run deadline for the final event and the state update.
BACKSTOP_GRACE_SECONDS = 10.0

# Checkpoint reads one GET /api/runs runs at a time: below the database pool's size, so other
# requests on the instance still get a connection.
LIST_READ_CONCURRENCY = 2

# Extra index rows GET /api/runs reads, for runs the index has but no checkpoint does.
LIST_INDEX_MARGIN = 10


def action_not_done(action: dict[str, Any]) -> bool:
    """An action the policy let through that then failed or was stopped: an error from the
    backend, a grant that did not match, or the gate refusing it on resume. A policy "deny" and a
    rejected or expired approval ("not_executed") are outcomes of their own, not failures."""
    status = action.get("result_status")
    if status in ("error", "needs_approval"):
        return True
    return status == "denied" and action.get("decision") != "deny"


class RunNotFound(Exception):
    pass


class RunNotResumable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def sse(event: str, data: dict[str, Any]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()


def new_run_id() -> str:
    return "run_" + secrets.token_urlsafe(12)


class RunService:
    def __init__(self, services: AppServices) -> None:
        self.s = services

    def _config(self, run_id: str) -> dict[str, Any]:
        return {
            "configurable": {"thread_id": run_id},
            "recursion_limit": self.s.settings.graph_recursion_limit,
        }

    def _meter(self, run_id: str, principal: Principal, usage: dict[str, Any] | None) -> RunMeter:
        return RunMeter(
            run_id=run_id,
            user_id=principal.user_id,
            limits=self.s.run_limits(),
            usage=RunUsage.model_validate(usage) if usage else None,
            deadline_seconds=self.s.settings.run_deadline_seconds,
        )

    async def state(self, run_id: str) -> dict[str, Any] | None:
        await self.s.ready()
        snapshot = await self.s.graph.aget_state(self._config(run_id))
        return dict(snapshot.values) if snapshot and snapshot.values else None

    async def get_owned(self, run_id: str, principal: Principal) -> dict[str, Any]:
        """The run's state if the caller owns it (or is an admin). Someone else's run is
        reported as not found, so run ids cannot be probed."""
        values = await self.state(run_id)
        if values is None:
            raise RunNotFound(run_id)
        if values.get("user_id") != principal.user_id and principal.role is not Role.ADMIN:
            raise RunNotFound(run_id)
        return values

    async def recent(self, principal: Principal, *, limit: int) -> list[dict[str, Any]]:
        """The caller's own runs, newest first: id, question, status and when it started. Admins
        read any run by id, but this list is the caller's own, like a history."""
        await self.s.ready()
        # The index may hold a few runs with no checkpoint (a start that failed early), so it is
        # read with a margin, and checkpoints are read in small batches until the list is full: a
        # list cannot hold every pooled connection, and stops reading once it has enough.
        refs = await self.s.runs.recent(principal.user_id, limit=limit + LIST_INDEX_MARGIN)
        out: list[dict[str, Any]] = []
        for start in range(0, len(refs), LIST_READ_CONCURRENCY):
            batch = refs[start : start + LIST_READ_CONCURRENCY]
            snapshots = await asyncio.gather(
                *(self.s.graph.aget_state(self._config(r.run_id)) for r in batch)
            )
            for ref, snapshot in zip(batch, snapshots, strict=True):
                if not snapshot or not snapshot.values:
                    continue  # indexed, but no checkpoint was written: its run page would say not found
                values = dict(snapshot.values)
                if values.get("user_id") != principal.user_id:
                    continue  # the checkpoint is the owner of record, as in get_owned
                waiting = "approval" in (snapshot.next or ())
                out.append(
                    {
                        "run_id": ref.run_id,
                        "created_at": ref.created_at.isoformat(),
                        "question": values.get("question"),
                        "status": "awaiting_approval" if waiting else values.get("status", "running"),
                        "stop_reason": values.get("stop_reason"),
                        # An action that passed the policy and then failed or did not run, so the
                        # list agrees with the run page's banner.
                        "action_failed": any(action_not_done(a) for a in values.get("actions", [])),
                    }
                )
                if len(out) == limit:
                    return out
        return out

    # --- invocations ----------------------------------------------------------------------------

    async def start(self, principal: Principal, question: str) -> AsyncIterator[bytes]:
        await self.s.ready()
        run_id = new_run_id()
        try:
            await self.s.runs.add(RunRef(run_id=run_id, user_id=principal.user_id))
        except Exception:
            # The index only feeds the run list; a run without an entry still works by its id.
            logger.exception("run_index_write_failed")
        initial: dict[str, Any] = {
            "run_id": run_id,
            "user_id": principal.user_id,
            "role": principal.role.value,
            "status": "running",
            "tool_calls": 0,
            "revisions": 0,
            "actions": [],
            "evidence": {},
        }
        inv = Invocation(
            deps=self.s.graph_deps,
            principal=principal,
            meter=self._meter(run_id, principal, None),
            raw_question=question,
        )
        # aclosing: when the server closes this stream, the inner one is closed too, so its
        # disconnect handling runs now rather than whenever the generator is garbage-collected.
        async with contextlib.aclosing(self._invoke(run_id, initial, inv, kind="start")) as chunks:
            async for chunk in chunks:
                yield chunk

    async def check_resumable(self, run_id: str, principal: Principal) -> dict[str, Any]:
        values = await self.get_owned(run_id, principal)
        if values.get("user_id") != principal.user_id:
            raise RunNotFound(run_id)  # admins can read a run; only its requester resumes it
        snapshot = await self.s.graph.aget_state(self._config(run_id))
        if "approval" not in (snapshot.next or ()):
            raise RunNotResumable("not_waiting_for_approval")
        for record in await self.s.approvals.for_run(run_id):
            if record.status == "pending":
                expired = await self.s.approvals.expire(record.id)
                if expired is None:
                    raise RunNotResumable("approval_pending")
                await self._audit(run_id, principal, "approval_expired", {"approval_id": record.id})
        return values

    async def resume(self, principal: Principal, run_id: str, values: dict[str, Any]) -> AsyncIterator[bytes]:
        """Continue a run that waited for approval. The caller's role comes from the token on
        this request, so the tool gate re-checks against the role the requester has now."""
        await self.s.ready()
        inv = Invocation(
            deps=self.s.graph_deps,
            principal=principal,
            meter=self._meter(run_id, principal, values.get("usage")),
        )
        command: Command[Any] = Command(resume={"resumed_by": principal.user_id})
        async with contextlib.aclosing(self._invoke(run_id, command, inv, kind="resume")) as chunks:
            async for chunk in chunks:
                yield chunk

    async def _invoke(
        self, run_id: str, graph_input: Any, inv: Invocation, *, kind: str
    ) -> AsyncGenerator[bytes]:
        run_token = run_id_var.set(run_id)
        config = self._config(run_id)
        # The run's span is started, not made current: this generator yields to the server
        # between chunks, so the graph's node spans name it as their parent explicitly instead.
        run_span = tracer().start_span(
            "agent.run",
            attributes={
                "agent.run_id": run_id,
                "agent.invocation": kind,
                "enduser.role": inv.principal.role.value,
            },
        )
        inv.trace_context = trace.set_span_in_context(run_span)
        yield sse("status", {"run_id": run_id, "stage": "started"})
        stop: str | None = None
        try:
            async with asyncio.timeout(self.s.settings.run_deadline_seconds + BACKSTOP_GRACE_SECONDS):
                async for mode, chunk in self.s.graph.astream(
                    graph_input, config, context=inv, stream_mode=["custom", "updates"]
                ):
                    if mode == "custom":
                        yield sse(chunk["event"], {"run_id": run_id, **chunk["data"]})
                    elif mode == "updates" and "__interrupt__" in chunk:
                        yield sse("status", {"run_id": run_id, "stage": "awaiting_approval"})
        except (asyncio.CancelledError, GeneratorExit):
            # The client went away and the server is closing the stream. Record the run as
            # stopped (shielded, so the cancellation does not interrupt the write), then let the
            # cancellation continue. A run that is waiting for approval has already returned.
            await asyncio.shield(self._record_stop(run_id, inv, "client_disconnected"))
            raise
        except GraphRecursionError:
            stop = "recursion_limit"
        except TimeoutError:
            stop = "deadline_exceeded"
        except Exception as exc:
            logger.exception("run_failed", extra={"exc_type": type(exc).__name__})
            stop = "internal_error"
        finally:
            with contextlib.suppress(ValueError):  # closed from another context (client gone)
                run_id_var.reset(run_token)
            usage = inv.meter.usage
            run_span.set_attribute("agent.tokens", usage.tokens)
            run_span.set_attribute("agent.cost_micro_usd", usage.cost_micro_usd)
            if stop is not None:
                set_error(run_span, stop)
            run_span.end()
        if stop is not None:
            async for chunk in self._stopped(run_id, inv, stop):
                yield chunk

    async def _record_stop(self, run_id: str, inv: Invocation, reason: str) -> None:
        """Mark the checkpoint as finished, so the run cannot be resumed half-way, and audit it."""
        usage = inv.meter.usage
        try:
            await self.s.graph.aupdate_state(
                self._config(run_id),
                {"status": "stopped", "stop_reason": reason, "usage": usage.model_dump(mode="json")},
                as_node="finalize",
            )
        except Exception:
            logger.exception("run_stop_not_saved")
        await self._audit(
            run_id,
            inv.principal,
            "run_finished",
            {
                "status": "stopped",
                "stop_reason": reason,
                "tokens": usage.tokens,
                "cost_micro_usd": usage.cost_micro_usd,
            },
        )

    async def _stopped(self, run_id: str, inv: Invocation, reason: str) -> AsyncIterator[bytes]:
        """End a run the graph could not finish itself: record why and tell the client."""
        await self._record_stop(run_id, inv, reason)
        usage = inv.meter.usage
        if reason == "internal_error":
            yield sse(
                "error", {"run_id": run_id, "code": "internal_error", "request_id": request_id_var.get()}
            )
        yield sse(
            "final",
            {
                "run_id": run_id,
                "status": "stopped",
                "stop_reason": reason,
                "answer": "The run stopped before it could finish.",
                "citations": [],
                "verified": False,
                "usage": {"tokens": usage.tokens, "cost_micro_usd": usage.cost_micro_usd},
            },
        )

    async def _audit(self, run_id: str, principal: Principal, event: str, detail: dict[str, Any]) -> None:
        await self.s.audit.append(
            AuditEntry(
                run_id=run_id,
                actor_id=principal.user_id,
                actor_role=principal.role.value,
                event=event,
                detail=detail,
            )
        )


def public_view(values: dict[str, Any], *, waiting: bool) -> dict[str, Any]:
    """What GET /runs/{id} returns: no message history, no raw tool results."""
    actions = [
        {
            k: a.get(k)
            for k in (
                "tool",
                "args",
                "decision",
                "reason",
                "approval_id",
                "approval_status",
                "result_status",
                "result_reason",
            )
        }
        for a in values.get("actions", [])
    ]
    usage = values.get("usage") or {}
    return {
        "run_id": values.get("run_id"),
        "status": "awaiting_approval" if waiting else values.get("status"),
        "stop_reason": values.get("stop_reason"),
        "route": values.get("route"),
        "question": values.get("question"),
        "plan": values.get("plan"),
        "actions": actions,
        "final": values.get("final"),
        "usage": {"tokens": usage.get("tokens", 0), "cost_micro_usd": usage.get("cost_micro_usd", 0)},
    }
