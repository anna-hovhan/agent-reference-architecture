"""Every row of the policy table, the tool gate, idempotent replays and the audit trail."""

from __future__ import annotations

from decimal import Decimal

import pytest

from agent_api.tools.executor import ApprovalGrant, args_digest
from agent_api.tools.policy import authorize_action
from tests.support import seed_pii
from tests.support.tools import Kit, kit, principal

THRESHOLD = Decimal("50")
ROLES = ["viewer", "agent", "approver", "admin"]

ARGS = {
    "search_knowledge_base": {"query": "refund window"},
    "get_customer": {"customer_ref": "CUS-0001"},
    "get_order": {"order_id": "ORD-100231"},
    "create_ticket": {
        "customer_id": "CUS-0001",
        "subject": "Login issue",
        "body": "Cannot log in",
        "priority": "normal",
    },
    "issue_refund": {"order_id": "ORD-100232", "amount": "20.00", "reason": "late delivery"},
    "close_account": {"customer_id": "CUS-0004", "reason": "customer request"},
}

# role -> tool -> expected outcome (docs/PLAN.md section 5)
EXPECTED = {
    "viewer": {"search_knowledge_base": "allow", **{t: "deny" for t in list(ARGS)[1:]}},
    **{
        role: {
            "search_knowledge_base": "allow",
            "get_customer": "allow",
            "get_order": "allow",
            "create_ticket": "allow",
            "issue_refund": "allow",
            "close_account": "needs_approval",
        }
        for role in ("agent", "approver", "admin")
    },
}


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("tool", list(ARGS))
async def test_policy_table(role: str, tool: str) -> None:
    k = await kit()
    decision = authorize_action(
        principal(role), tool, ARGS[tool], registry=k.registry, refund_threshold=THRESHOLD
    )
    assert decision.outcome == EXPECTED[role][tool], decision.reason


@pytest.mark.parametrize(
    ("amount", "outcome"),
    [
        ("0.01", "allow"),
        ("50", "allow"),
        ("50.00", "allow"),
        ("50.01", "needs_approval"),
        ("120", "needs_approval"),
        ("abc", "needs_approval"),
    ],
)
async def test_refund_threshold(amount: str, outcome: str) -> None:
    k = await kit()
    args = {**ARGS["issue_refund"], "amount": amount}
    assert (
        authorize_action(
            principal(), "issue_refund", args, registry=k.registry, refund_threshold=THRESHOLD
        ).outcome
        == outcome
    )


async def test_unknown_tool_and_bad_arguments_are_denied() -> None:
    k = await kit()
    assert (
        authorize_action(
            principal("admin"), "drop_tables", {}, registry=k.registry, refund_threshold=THRESHOLD
        ).reason
        == "unknown_tool"
    )
    extra = {**ARGS["issue_refund"], "approved": True}
    assert (
        authorize_action(
            principal(), "issue_refund", extra, registry=k.registry, refund_threshold=THRESHOLD
        ).reason
        == "invalid_arguments"
    )


async def test_strict_tool_schemas() -> None:
    k = await kit()
    for spec in k.registry.all():
        definition = spec.definition()
        schema = definition["input_schema"]
        assert definition["strict"] is True
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


async def test_viewer_sees_only_viewer_tools() -> None:
    k = await kit()
    from agent_api.security.rbac import Role

    assert [d["name"] for d in k.registry.definitions_for(Role.VIEWER)] == ["search_knowledge_base"]


# --- executor ---------------------------------------------------------------------------------


async def test_gate_runs_again_at_execution() -> None:
    k = await kit()
    result = await k.executor.execute(
        "issue_refund", ARGS["issue_refund"], ctx=k.ctx(principal("viewer")), call_id="c1"
    )
    assert result.status == "denied"
    assert k.backend.refunds == {}
    assert (await k.audit.list())[-1].event == "tool_denied"


async def test_idempotent_replay_runs_once() -> None:
    k = await kit()
    ctx = k.ctx(principal())
    first = await k.executor.execute("issue_refund", ARGS["issue_refund"], ctx=ctx, call_id="toolu_1")
    second = await k.executor.execute("issue_refund", ARGS["issue_refund"], ctx=ctx, call_id="toolu_1")
    assert first.status == "ok"
    assert second.status == "replayed"
    assert second.content == first.content
    assert len(k.backend.refunds) == 1
    assert k.backend.orders["ORD-100232"]["refunded"] == Decimal("20.00")
    # A different call is a different action.
    third = await k.executor.execute("issue_refund", ARGS["issue_refund"], ctx=ctx, call_id="toolu_2")
    assert third.status == "ok"
    assert len(k.backend.refunds) == 2


async def test_backend_is_idempotent_on_its_own() -> None:
    k = await kit()
    key = "run_1:same"
    a = k.backend.issue_refund(order_id="ORD-100231", amount=Decimal("5"), reason="r", key=key)
    b = k.backend.issue_refund(order_id="ORD-100231", amount=Decimal("5"), reason="r", key=key)
    assert a == b
    assert k.backend.orders["ORD-100231"]["refunded"] == Decimal("5")


async def test_failed_write_releases_the_key() -> None:
    k = await kit()
    ctx = k.ctx(principal())
    too_much = {**ARGS["issue_refund"], "amount": "500"}
    grant = _grant(k, too_much, approver="user_lead")
    failed = await k.executor.execute("issue_refund", too_much, ctx=ctx, call_id="c9", grant=grant)
    assert failed.status == "error"
    assert await k.kv.get("idem:run_1:c9") is None


def _grant(
    k: Kit,
    args: dict[str, str],
    *,
    tool: str = "issue_refund",
    approver: str = "user_lead",
    requester: str = "user_agent",
    status: str = "approved",
    run_id: str = "run_1",
) -> ApprovalGrant:
    return ApprovalGrant("apr_1", run_id, tool, args_digest(tool, args), requester, approver, status)  # type: ignore[arg-type]


async def test_needs_approval_requires_a_matching_grant() -> None:
    k = await kit()
    ctx = k.ctx(principal())
    big = {**ARGS["issue_refund"], "amount": "120"}
    assert (
        await k.executor.execute("issue_refund", big, ctx=ctx, call_id="c1")
    ).reason == "approval_required"
    other_args = {**big, "amount": "119"}
    assert (
        await k.executor.execute("issue_refund", big, ctx=ctx, call_id="c1", grant=_grant(k, other_args))
    ).reason == "approval_does_not_match_action"
    assert (
        await k.executor.execute(
            "issue_refund", big, ctx=ctx, call_id="c1", grant=_grant(k, big, status="rejected")
        )
    ).reason == "approval_rejected"
    assert (
        await k.executor.execute(
            "issue_refund", big, ctx=ctx, call_id="c1", grant=_grant(k, big, run_id="run_2")
        )
    ).reason == "approval_does_not_match_action"
    assert (
        await k.executor.execute(
            "issue_refund", big, ctx=ctx, call_id="c1", grant=_grant(k, big, approver="user_agent")
        )
    ).reason == "approver_is_requester"
    assert k.backend.refunds == {}
    ok = await k.executor.execute("issue_refund", big, ctx=ctx, call_id="c1", grant=_grant(k, big))
    assert ok.status == "ok"
    assert len(k.backend.refunds) == 1


async def test_close_account_rules() -> None:
    k = await kit()
    ctx = k.ctx(principal())
    open_orders = {"customer_id": "CUS-0005", "reason": "request"}
    result = await k.executor.execute(
        "close_account",
        open_orders,
        ctx=ctx,
        call_id="c1",
        grant=_grant(k, open_orders, tool="close_account"),
    )
    assert result.status == "error"
    assert "open orders" in (result.reason or "")
    closable = ARGS["close_account"]
    done = await k.executor.execute(
        "close_account", closable, ctx=ctx, call_id="c2", grant=_grant(k, closable, tool="close_account")
    )
    assert done.status == "ok"
    assert k.backend.customers["CUS-0004"]["status"] == "closed"


async def test_customer_fields_are_masked_and_placeholders_resolve() -> None:
    from agent_api.guardrails.pii import PiiVault, redact

    k = await kit()
    vault = PiiVault()
    redacted = redact("customer.three@example.com", vault).text
    ctx = k.ctx(principal())
    ctx.vault = vault
    result = await k.executor.execute("get_customer", {"customer_ref": redacted}, ctx=ctx, call_id="c1")
    assert result.status == "ok"
    assert result.content["customer_id"] == "CUS-0003"
    assert result.content["email"] == "c***@example.com"
    assert result.content["phone"] == "***0103"
    assert "customer.three@example.com" not in result.for_model()
    # The audit entry keeps the placeholder, not the value.
    assert (await k.audit.list())[-1].detail["args"]["customer_ref"] == "[EMAIL_1]"


async def test_search_records_retrieved_chunks() -> None:
    k = await kit()
    ctx = k.ctx(principal("viewer"))
    result = await k.executor.execute(
        "search_knowledge_base", {"query": "refund standard orders"}, ctx=ctx, call_id="c1"
    )
    assert result.status == "ok"
    assert set(ctx.retrieved) == {r["chunk_id"] for r in result.content["results"]}


async def test_audit_entries_are_redacted() -> None:
    k = await kit()
    ctx = k.ctx(principal())
    args = {
        "customer_id": "CUS-0001",
        "subject": "Card issue",
        "body": f"Customer read out {seed_pii.CARD} and {seed_pii.EMAIL}",
        "priority": "high",
    }
    assert (await k.executor.execute("create_ticket", args, ctx=ctx, call_id="c1")).status == "ok"
    dumped = str([e.model_dump() for e in await k.audit.list()])
    for value in (seed_pii.CARD, seed_pii.EMAIL):
        assert value not in dumped
    assert "tool_executed" in dumped


def test_action_not_done_tells_failures_from_policy_outcomes() -> None:
    from agent_api.runs.service import action_not_done

    assert action_not_done({"decision": "needs_approval", "result_status": "error"})
    assert action_not_done({"decision": "needs_approval", "result_status": "needs_approval"})
    assert action_not_done({"decision": "needs_approval", "result_status": "denied"})  # gate, on resume
    assert not action_not_done({"decision": "deny", "result_status": "denied"})  # the policy's own deny
    assert not action_not_done({"decision": "needs_approval", "result_status": "not_executed"})
    assert not action_not_done({"decision": "allow", "result_status": "ok"})
    assert not action_not_done({"decision": "allow", "result_status": "replayed"})
    assert not action_not_done({"decision": "allow", "result_status": "in_progress"})
