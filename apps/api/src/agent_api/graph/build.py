"""The run graph (docs/PLAN.md section 6).

    input_guard -> triage -+- direct:  retrieve -> answer ----+
                           +- planned: planner -> research ---+
                                                              v
                             authorize_actions -> approval (interrupt only) -> execute_actions
                                                              v
                             validator --(revise, at most once)--> research
                                                              v
                             output_guard -> finalize

Every node runs inside `_guarded`: a gateway error (budget, deadline, refusal, truncation,
outage) or an unexpected exception ends the run through `finalize` with a recorded reason,
never an exception to the user. Nodes take their services from the invocation context, so the
state stays plain data.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal, cast

from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from agent_api.approvals.store import new_record
from agent_api.audit.log import AuditEntry
from agent_api.gateway.cache import CachedAnswer
from agent_api.gateway.errors import GatewayError
from agent_api.gateway.models import GraphRole
from agent_api.graph import prompts
from agent_api.graph.context import Invocation
from agent_api.graph.state import Action, RunState
from agent_api.guardrails.output import CITATION, UNVERIFIED, DraftAnswer
from agent_api.guardrails.pii import mask_text
from agent_api.guardrails.untrusted import wrap
from agent_api.observability.tracing import set_error, tracer
from agent_api.tools.executor import ToolContext, args_digest
from agent_api.tools.policy import authorize_action

logger = logging.getLogger(__name__)

Node = Callable[[RunState, Runtime[Invocation]], Awaitable[dict[str, Any]]]
STOPPED = ("stopped", "blocked")


# --- structured outputs -----------------------------------------------------------------------


class TriageDecision(BaseModel):
    route: Literal["direct", "planned"]
    reason: str = Field(max_length=300)


class PlanStep(BaseModel):
    description: str = Field(max_length=300)
    tools: list[str]


class Plan(BaseModel):
    steps: list[PlanStep] = Field(max_length=8)


class ValidatorVerdict(BaseModel):
    verdict: Literal["pass", "revise", "fail"]
    issues: list[str] = Field(default_factory=list, max_length=6)


# --- helpers ----------------------------------------------------------------------------------


def _emit(runtime: Runtime[Invocation], event: str, **data: Any) -> None:
    runtime.stream_writer({"event": event, "data": data})


async def _audit(inv: Invocation, run_id: str, event: str, detail: dict[str, Any]) -> None:
    await inv.deps.audit.append(
        AuditEntry(
            run_id=run_id,
            actor_id=inv.principal.user_id,
            actor_role=inv.principal.role.value,
            event=event,
            detail=detail,
        )
    )


def _evidence_block(evidence: dict[str, dict[str, str]]) -> str:
    if not evidence:
        return "No knowledge-base evidence was found."
    return "\n".join(wrap("document", f"{e['title']}: {e['text']}", ref=cid) for cid, e in evidence.items())


OUTCOME_FEEDBACK = "Report what happened to each action, as the action log records it."


def _has_outcomes(actions: list[Action]) -> bool:
    return any(a.get("result_status") is not None for a in actions)


def _action_log(actions: list[Action], known: Callable[[str], bool]) -> str:
    """The system's record of each proposed action. The status words are set by policy code,
    approvals and the backend, never by a model, so they go outside the untrusted tags, and so
    does the tool name when it is a registered tool. Arguments, reasons and results can carry
    model or backend text and stay inside."""
    lines = []
    for a in actions:
        if a.get("result_status") is None and a.get("approval_status") is None:
            continue
        tool = a["tool"] if known(a["tool"]) else "unknown tool"
        detail = json.dumps(
            {
                "args": a["args"],
                "policy_reason": a.get("reason"),
                "result_reason": a.get("result_reason"),
                "result": a.get("result"),
            },
            default=str,
        )
        lines.append(
            f"- {tool}: policy {a['decision']}, approval {a.get('approval_status') or 'none'}, "
            f"result {a.get('result_status') or 'not run'}\n  "
            f"{wrap('action', mask_text(detail, level='full'))}"
        )
    return "\n".join(lines)


def _tool_context(state: RunState, inv: Invocation) -> ToolContext:
    return ToolContext(
        principal=inv.principal,
        run_id=state["run_id"],
        backend=inv.deps.backend,
        retriever=inv.deps.retriever,
        vault=inv.vault,
        top_k=inv.deps.top_k,
    )


async def _screen_chunks(
    state: RunState, inv: Invocation, chunks: dict[str, dict[str, str]]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Injection-screen retrieved chunks; return the clean ones and the ids dropped."""
    if not chunks:
        return {}, []
    results = await inv.deps.screen.screen(
        {cid: c["text"] for cid, c in chunks.items()}, kind="document", meter=inv.meter
    )
    dropped = [cid for cid, r in results.items() if r.blocked]
    if dropped:
        await _audit(inv, state["run_id"], "chunks_dropped", {"chunk_ids": dropped})
    return {cid: c for cid, c in chunks.items() if cid not in dropped}, dropped


def _guarded(name: str, node: Node) -> Node:
    async def run(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
        inv = runtime.context
        with tracer().start_as_current_span(
            f"node.{name}",
            context=inv.trace_context,
            attributes={
                "agent.run_id": state.get("run_id") or inv.meter.run_id,
                "agent.node": name,
                "enduser.role": inv.principal.role.value,
            },
            record_exception=False,
            set_status_on_exception=False,
        ) as current:
            try:
                update = await node(state, runtime)
            except GraphBubbleUp:
                current.set_attribute("agent.interrupted", True)
                raise  # interrupts and other control flow belong to LangGraph
            except GatewayError as exc:
                provider = {k: v for k, v in exc.details.items() if k in ("status", "provider_code")}
                logger.info("run_stopped", extra={"node": name, "reason": exc.reason, **provider})
                set_error(current, exc.reason)
                update = {"status": "stopped", "stop_reason": exc.reason}
            except Exception as exc:
                logger.exception("node_failed", extra={"node": name, "exc_type": type(exc).__name__})
                current.record_exception(exc)
                set_error(current, "internal_error")
                update = {"status": "stopped", "stop_reason": "internal_error"}
            update["usage"] = inv.meter.usage.model_dump(mode="json")
            return update

    return run


def _after(next_node: str) -> Callable[[RunState], str]:
    def route(state: RunState) -> str:
        return "finalize" if state.get("status") in STOPPED else next_node

    return route


# --- nodes ------------------------------------------------------------------------------------


async def input_guard(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    if state.get("question"):
        return {}  # resumed run: the input was screened in the first invocation
    _emit(runtime, "status", stage="screening_input")
    verdict = await inv.deps.input_guard.check(inv.raw_question or "", vault=inv.vault, meter=inv.meter)
    detail = verdict.model_dump(exclude={"redacted_text"})
    await _audit(inv, state["run_id"], "input_verdict", {**detail, "question": verdict.redacted_text})
    update: dict[str, Any] = {"question": verdict.redacted_text, "input_verdict": detail}
    if not verdict.allowed:
        return {**update, "status": "blocked", "stop_reason": verdict.reason or "input_blocked"}
    cached = await inv.deps.cache.get(verdict.redacted_text, inv.principal.role.value)
    if cached is not None:
        _emit(runtime, "status", stage="cache_hit")
        final = {
            "answer": cached.answer,
            "citations": cached.citations,
            "verified": True,
            "removed_sentences": 0,
        }
        return {**update, "final": final, "cached": True, "route": "direct"}
    return update


async def triage(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="triage")
    result = await inv.deps.gateway.parse(
        GraphRole.TRIAGE,
        TriageDecision,
        meter=inv.meter,
        system=prompts.TRIAGE,
        messages=[{"role": "user", "content": wrap("question", state["question"])}],
    )
    return {"route": result.output.route}


async def retrieve(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="retrieving")
    hits = await inv.deps.retriever.search(state["question"], role=inv.principal.role, k=inv.deps.top_k)
    chunks = {h.id: {"title": h.title, "text": h.text} for h in hits}
    clean, dropped = await _screen_chunks(state, inv, chunks)
    _emit(
        runtime, "tool", name="search_knowledge_base", status="ok", results=len(clean), dropped=len(dropped)
    )
    return {"evidence": clean}


async def answer(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="answering")
    content = (
        f"Question:\n{wrap('question', state['question'])}"
        f"\n\nEvidence:\n{_evidence_block(state.get('evidence', {}))}"
        "\n\nAnswer from the evidence only, citing chunk ids in square brackets."
    )
    result = await inv.deps.gateway.parse(
        GraphRole.RESEARCH,
        DraftAnswer,
        meter=inv.meter,
        system=prompts.RESEARCH,
        messages=[{"role": "user", "content": content}],
    )
    return {"draft": result.output.model_dump()}


async def planner(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="planning")
    result = await inv.deps.gateway.parse(
        GraphRole.PLANNER,
        Plan,
        meter=inv.meter,
        system=prompts.PLANNER,
        messages=[
            {
                "role": "user",
                "content": f"Caller role: {inv.principal.role.value}\n"
                f"Request:\n{wrap('question', state['question'])}",
            }
        ],
    )
    plan = result.output.model_dump()
    _emit(runtime, "plan", steps=[s["description"] for s in plan["steps"]])
    return {"plan": plan}


async def research(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    """The bounded tool loop. Read tools run now (through the gate); write tools are recorded
    as proposed actions for `authorize_actions`, never executed here."""
    inv = runtime.context
    deps = inv.deps
    _emit(runtime, "status", stage="researching")
    evidence = dict(state.get("evidence", {}))
    actions: list[Action] = list(state.get("actions", []))
    proposed_ids = {a["call_id"] for a in actions}
    tool_calls = state.get("tool_calls", 0)
    ctx = _tool_context(state, inv)

    intro = f"Request:\n{wrap('question', state['question'])}"
    if state.get("plan"):
        intro += "\n\nPlan:\n" + "\n".join(f"- {s['description']}" for s in state["plan"]["steps"])  # type: ignore[index]
    if state.get("feedback"):
        feedback = wrap("review", state.get("feedback") or "")
        intro += f"\n\nA reviewer asked for changes to the previous draft:\n{feedback}"
    log = _action_log(list(state.get("actions", [])), lambda n: deps.executor.registry.get(n) is not None)
    if log:
        # Actions run after the first draft (an allowed one, or one approved on resume), so a
        # revision needs their outcomes; without them it cannot say whether a refund happened.
        intro += f"\n\nAction log, the system's record of each proposed action and its outcome:\n{log}"
    if evidence:
        intro += f"\n\nEvidence found so far:\n{_evidence_block(evidence)}"
    messages: list[dict[str, Any]] = [{"role": "user", "content": intro}]
    revising = bool(state.get("revisions"))
    tools = deps.executor.registry.definitions_for(inv.principal.role, kind="read" if revising else None)

    while True:
        response = await deps.gateway.create(
            GraphRole.RESEARCH, meter=inv.meter, system=prompts.RESEARCH, messages=messages, tools=tools
        )
        messages.append(response.as_assistant_message())
        if response.stop_reason != "tool_use":
            text = response.text.strip()
            draft = DraftAnswer(answer=text or UNVERIFIED, citations=sorted(set(CITATION.findall(text))))
            return {
                "draft": draft.model_dump(),
                "revise": False,
                "evidence": evidence,
                "actions": actions,
                "tool_calls": tool_calls,
                "research_messages": messages,
            }
        results: list[dict[str, Any]] = []
        for call in response.tool_uses:
            tool_calls += 1
            if tool_calls > deps.max_tool_calls:
                return {
                    "status": "stopped",
                    "stop_reason": "max_tool_calls",
                    "evidence": evidence,
                    "actions": actions,
                    "tool_calls": tool_calls,
                    "research_messages": messages,
                }
            name, args, call_id = call["name"], dict(call.get("input") or {}), call["id"]
            spec = deps.executor.registry.get(name)
            if spec is None or spec.kind == "write":
                if revising:
                    refused = {"status": "denied", "reason": "actions are not proposed during a revision"}
                    results.append(
                        {"type": "tool_result", "tool_use_id": call_id, "content": json.dumps(refused)}
                    )
                    continue
                if call_id not in proposed_ids:
                    proposed_ids.add(call_id)
                    actions.append(
                        Action(
                            call_id=call_id,
                            tool=name,
                            args=args,
                            decision="deny",
                            reason="not_checked",
                            approval_id=None,
                            approval_status=None,
                            result_status=None,
                            result=None,
                        )
                    )
                _emit(runtime, "tool", name=name, status="proposed")
                body: dict[str, Any] = {
                    "status": "proposed",
                    "note": "Recorded for the policy check; it has not happened.",
                }
            else:
                result = await deps.executor.execute(name, args, ctx=ctx, call_id=call_id)
                body = {"status": result.status, "reason": result.reason, **result.content}
                if name == "search_knowledge_base" and result.status == "ok":
                    found = {
                        r["chunk_id"]: {"title": r["title"], "text": r["text"]}
                        for r in result.content["results"]
                    }
                    clean, dropped = await _screen_chunks(state, inv, found)
                    evidence.update(clean)
                    body["results"] = [r for r in result.content["results"] if r["chunk_id"] in clean]
                    if dropped:
                        body["removed"] = f"{len(dropped)} result(s) failed screening and were removed"
                _emit(runtime, "tool", name=name, status=result.status)
            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call_id,
                    "content": wrap("tool_result", json.dumps(body, default=str)),
                }
            )
        messages.append({"role": "user", "content": results})


async def authorize_actions(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    """Policy decision for each proposed action; creates approval records (idempotent ids).
    The approval node after this one only waits."""
    inv = runtime.context
    deps = inv.deps
    actions: list[Action] = []
    waiting = []
    for action in state.get("actions", []):
        if action["reason"] != "not_checked":
            actions.append(action)
            continue
        decision = authorize_action(
            inv.principal,
            action["tool"],
            action["args"],
            registry=deps.executor.registry,
            refund_threshold=deps.refund_threshold,
        )
        updated = Action(**{**action, "decision": decision.outcome, "reason": decision.reason})
        if decision.outcome == "needs_approval":
            record = await deps.approvals.create_if_absent(
                new_record(
                    run_id=state["run_id"],
                    call_id=action["call_id"],
                    tool=action["tool"],
                    args=action["args"],
                    digest=args_digest(action["tool"], action["args"]),
                    reason=decision.reason,
                    evidence=sorted(state.get("evidence", {})),
                    requester_id=inv.principal.user_id,
                    requester_role=inv.principal.role.value,
                    ttl_seconds=deps.approval_ttl_seconds,
                )
            )
            updated["approval_id"] = record.id
            updated["approval_status"] = record.status
            waiting.append(record.id)
            await _audit(
                inv,
                state["run_id"],
                "approval_requested",
                {
                    "approval_id": record.id,
                    "tool": action["tool"],
                    "args": action["args"],
                    "reason": decision.reason,
                },
            )
        elif decision.outcome == "deny":
            await _audit(
                inv, state["run_id"], "action_denied", {"tool": action["tool"], "reason": decision.reason}
            )
        actions.append(updated)
    update: dict[str, Any] = {"actions": actions}
    if waiting:
        update["status"] = "awaiting_approval"
        _emit(runtime, "approval_required", approval_ids=waiting)
    return update


async def approval(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    """Waits for decisions. No side effects: LangGraph re-runs this node from the top on resume,
    so it only reads state and the approval store, and calls `interrupt`."""
    inv = runtime.context
    pending = [
        a
        for a in state.get("actions", [])
        if a["decision"] == "needs_approval" and a["approval_status"] == "pending"
    ]
    if not pending:
        return {}
    interrupt({"run_id": state["run_id"], "approval_ids": [a["approval_id"] for a in pending]})
    records = {r.id: r for r in await inv.deps.approvals.for_run(state["run_id"])}
    actions = []
    for action in state.get("actions", []):
        record = records.get(action["approval_id"] or "")
        actions.append(Action(**{**action, "approval_status": record.status}) if record else action)
    still = any(a["decision"] == "needs_approval" and a["approval_status"] == "pending" for a in actions)
    return {"actions": actions, "status": "awaiting_approval" if still else "running"}


def _after_approval(state: RunState) -> str:
    if state.get("status") in STOPPED:
        return "finalize"
    if state.get("status") == "awaiting_approval":
        return "approval"
    return "execute_actions"


async def execute_actions(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    deps = inv.deps
    ctx = _tool_context(state, inv)
    actions: list[Action] = []
    for action in state.get("actions", []):
        if action["result_status"] is not None:
            actions.append(action)
            continue
        grant = None
        if action["decision"] == "deny" or (
            action["decision"] == "needs_approval" and action["approval_status"] != "approved"
        ):
            status = "not_executed" if action["decision"] == "needs_approval" else "denied"
            actions.append(Action(**{**action, "result_status": status}))
            _emit(
                runtime,
                "tool",
                name=action["tool"],
                status=status,
                reason=action["approval_status"] or action["reason"],
            )
            continue
        if action["decision"] == "needs_approval":
            record = await deps.approvals.get(action["approval_id"] or "")
            grant = record.grant() if record else None
        result = await deps.executor.execute(
            action["tool"], action["args"], ctx=ctx, call_id=action["call_id"], grant=grant
        )
        # Masked, since a backend may echo what it was sent; this text reaches the page and the state.
        why = mask_text(result.reason, level="full") if result.reason else None
        actions.append(
            Action(
                **{
                    **action,
                    "result_status": result.status,
                    "result": result.content or None,
                    "result_reason": why,
                }
            )
        )
        _emit(runtime, "tool", name=action["tool"], status=result.status, reason=why)
    return {"actions": actions, "status": "running"}


def _after_execute(state: RunState) -> str:
    if state.get("status") in STOPPED:
        return "finalize"
    # The direct path with nothing to act on relies on the output guard's grounding check.
    if state.get("route") == "direct" and not state.get("actions"):
        return "output_guard"
    return "validator"


async def validator(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="validating")
    acted = [
        {
            **{k: a[k] for k in ("tool", "args", "decision", "reason", "approval_status", "result_status")},
            "result_reason": a.get("result_reason"),
        }
        for a in state.get("actions", [])
    ]
    content = (
        f"Request:\n{wrap('question', state['question'])}"
        f"\n\nDraft:\n{wrap('draft', json.dumps(state.get('draft')))}"
        f"\n\nActions and their outcomes:\n{wrap('actions', json.dumps(acted, default=str))}"
        f"\n\nEvidence:\n{_evidence_block(state.get('evidence', {}))}"
    )
    result = await inv.deps.gateway.parse(
        GraphRole.VALIDATOR,
        ValidatorVerdict,
        meter=inv.meter,
        system=prompts.VALIDATOR,
        messages=[{"role": "user", "content": content}],
    )
    verdict = result.output
    update: dict[str, Any] = {"verdict": verdict.model_dump(), "revise": False}
    revisions = state.get("revisions", 0)
    if verdict.verdict == "pass" and revisions == 0 and _has_outcomes(state.get("actions", [])):
        # The draft was written before any action ran, so it can only say an action was proposed.
        # One revision with the action log lets the answer report what happened.
        if inv.deps.max_revisions > 0:
            update.update(revise=True, revisions=1, feedback=OUTCOME_FEEDBACK)
    elif verdict.verdict == "revise" and revisions < inv.deps.max_revisions:
        update.update(
            revise=True,
            revisions=state.get("revisions", 0) + 1,
            feedback="; ".join(verdict.issues) or "Revise the draft.",
        )
    elif verdict.verdict == "fail":
        update["draft"] = DraftAnswer(answer=UNVERIFIED).model_dump()
    return update


def _after_validator(state: RunState) -> str:
    if state.get("status") in STOPPED:
        return "finalize"
    return "research" if state.get("revise") else "output_guard"


async def output_guard(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    _emit(runtime, "status", stage="checking_answer")
    evidence = {cid: e["text"] for cid, e in state.get("evidence", {}).items()}
    final = await inv.deps.output_guard.check(
        state.get("draft") or {}, evidence=evidence, role=inv.principal.role, vault=inv.vault, meter=inv.meter
    )
    if state.get("route") == "direct" and not state.get("actions") and final.verified:
        model = inv.meter.usage.calls[-1].model if inv.meter.usage.calls else "unknown"
        await inv.deps.cache.put(
            state["question"],
            inv.principal.role.value,
            CachedAnswer(answer=final.answer, citations=final.citations, model=model),
        )
    return {"final": final.model_dump()}


STOP_MESSAGES = {
    "budget_exceeded": "The run stopped because it reached its spending limit.",
    "deadline_exceeded": "The run stopped because it reached its time limit.",
    "max_tool_calls": "The run stopped because it used the maximum number of tool calls.",
    "recursion_limit": "The run stopped because it took too many steps.",
    "model_refused": "The model declined this request.",
    "input_blocked": "This request was blocked by the input guard.",
}


async def finalize(state: RunState, runtime: Runtime[Invocation]) -> dict[str, Any]:
    inv = runtime.context
    status = state.get("status", "running")
    reason = state.get("stop_reason")
    final = dict(state.get("final") or {})
    if status in STOPPED or not final:
        key = "input_blocked" if status == "blocked" else (reason or "internal_error")
        message = STOP_MESSAGES.get(key, "The run stopped before it could finish.")
        if status == "blocked":
            message = "This request was blocked by the input guard and was not processed."
        sources = sorted(state.get("evidence", {}))
        final = {
            "answer": message,
            "citations": [],
            "verified": False,
            "removed_sentences": 0,
            "sources_found": sources,
        }
    final["actions"] = [
        {
            **{
                k: a[k]
                for k in ("tool", "decision", "reason", "approval_id", "approval_status", "result_status")
            },
            "result_reason": a.get("result_reason"),
        }
        for a in state.get("actions", [])
    ]
    final_status = status if status in STOPPED else "completed"
    if final_status == "completed":
        _emit(runtime, "message", text=final["answer"])
    usage = inv.meter.usage
    await _audit(
        inv,
        state["run_id"],
        "run_finished",
        {
            "status": final_status,
            "stop_reason": reason,
            "answer": final["answer"],
            "citations": final.get("citations", []),
            "tokens": usage.tokens,
            "cost_micro_usd": usage.cost_micro_usd,
            "model_calls": len(usage.calls),
        },
    )
    _emit(
        runtime,
        "final",
        status=final_status,
        stop_reason=reason,
        **final,
        usage={"tokens": usage.tokens, "cost_micro_usd": usage.cost_micro_usd},
    )
    return {"final": final, "status": final_status}


# --- graph ------------------------------------------------------------------------------------


def build_graph(checkpointer: Any) -> Any:
    graph = StateGraph(RunState, context_schema=Invocation)
    nodes: dict[str, Node] = {
        "input_guard": input_guard,
        "triage": triage,
        "retrieve": retrieve,
        "answer": answer,
        "planner": planner,
        "research": research,
        "authorize_actions": authorize_actions,
        "approval": approval,
        "execute_actions": execute_actions,
        "validator": validator,
        "output_guard": output_guard,
    }
    for name, node in nodes.items():
        graph.add_node(name, cast(Any, _guarded(name, node)))
    graph.add_node("finalize", cast(Any, finalize))

    graph.add_edge(START, "input_guard")
    graph.add_conditional_edges(
        "input_guard",
        lambda s: "finalize" if s.get("status") in STOPPED or s.get("cached") else "triage",
        ["finalize", "triage"],
    )
    graph.add_conditional_edges(
        "triage",
        lambda s: (
            "finalize"
            if s.get("status") in STOPPED
            else ("retrieve" if s.get("route") == "direct" else "planner")
        ),
        ["finalize", "retrieve", "planner"],
    )
    graph.add_conditional_edges("retrieve", _after("answer"), ["finalize", "answer"])
    graph.add_conditional_edges("answer", _after("authorize_actions"), ["finalize", "authorize_actions"])
    graph.add_conditional_edges("planner", _after("research"), ["finalize", "research"])
    graph.add_conditional_edges("research", _after("authorize_actions"), ["finalize", "authorize_actions"])
    graph.add_conditional_edges("authorize_actions", _after("approval"), ["finalize", "approval"])
    graph.add_conditional_edges("approval", _after_approval, ["finalize", "approval", "execute_actions"])
    graph.add_conditional_edges("execute_actions", _after_execute, ["finalize", "validator", "output_guard"])
    graph.add_conditional_edges("validator", _after_validator, ["finalize", "research", "output_guard"])
    graph.add_conditional_edges("output_guard", _after("finalize"), ["finalize"])
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer)
