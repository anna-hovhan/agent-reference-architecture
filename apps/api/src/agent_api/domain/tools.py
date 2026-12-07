"""The five support tools: input schemas, handlers, and their policy rows."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Literal

from pydantic import BaseModel

from agent_api.domain.backend import BackendError
from agent_api.guardrails.pii import PiiKind, partial_mask
from agent_api.security.rbac import Role
from agent_api.tools.executor import ToolContext
from agent_api.tools.registry import ToolInput, ToolRegistry, ToolSpec, always, never


class SearchInput(ToolInput):
    query: str


class CustomerInput(ToolInput):
    customer_ref: str
    resolvable_fields: ClassVar[tuple[str, ...]] = ("customer_ref",)


class OrderInput(ToolInput):
    order_id: str


class TicketInput(ToolInput):
    customer_id: str
    subject: str
    body: str
    priority: Literal["low", "normal", "high"]


class RefundInput(ToolInput):
    order_id: str
    amount: str
    reason: str


class CloseAccountInput(ToolInput):
    customer_id: str
    reason: str


def parse_amount(value: str) -> Decimal:
    try:
        amount = Decimal(value.strip())
    except (InvalidOperation, AttributeError) as exc:
        raise BackendError("The amount must be a number such as 25.00") from exc
    if not amount.is_finite() or amount <= 0 or amount.as_tuple().exponent < -2:  # type: ignore[operator]
        raise BackendError("The amount must be positive with at most two decimals")
    return amount


def refund_rule(args: BaseModel, threshold: Decimal) -> str | None:
    assert isinstance(args, RefundInput)
    try:
        amount = parse_amount(args.amount)
    except BackendError:
        return "amount_unreadable"  # an amount the gate cannot read goes to a person
    return "refund_above_threshold" if amount > threshold else None


def _key(ctx: ToolContext, call: BaseModel) -> str:
    if ctx.idempotency_key is None:
        raise BackendError("Write tools run only through the tool executor")
    return ctx.idempotency_key


async def search_knowledge_base(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, SearchInput)
    hits = await ctx.retriever.search(args.query, role=ctx.principal.role, k=ctx.top_k)
    for hit in hits:
        ctx.retrieved[hit.id] = hit
    return {"results": [{"chunk_id": h.id, "title": h.title, "text": h.text} for h in hits]}


def _masked_customer(customer: dict[str, Any], role: Role) -> dict[str, Any]:
    # get_customer needs the agent role, so every caller here is staff: partial hints only.
    return {
        "customer_id": customer["id"],
        "name": customer["name"],
        "email": partial_mask(PiiKind.EMAIL, customer["email"]),
        "phone": partial_mask(PiiKind.PHONE, customer["phone"]),
        "card": f"card ending {customer['card_last4']}",
        "status": customer["status"],
    }


async def get_customer(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, CustomerInput)
    ref = args.customer_ref.strip()
    customer = ctx.backend.customer_by_email(ref) if "@" in ref else ctx.backend.customer(ref)
    orders = [{"order_id": o["id"], "status": o["status"]} for o in ctx.backend.orders_for(customer["id"])]
    return {**_masked_customer(dict(customer), ctx.principal.role), "orders": orders}


async def get_order(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, OrderInput)
    order = ctx.backend.order(args.order_id)
    return {
        "order_id": order["id"],
        "customer_id": order["customer_id"],
        "status": order["status"],
        "items": order["items"],
        "total": str(order["total"]),
        "refunded": str(order["refunded"]),
    }


async def create_ticket(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, TicketInput)
    return ctx.backend.create_ticket(
        customer_id=args.customer_id,
        subject=args.subject,
        body=args.body,
        priority=args.priority,
        key=_key(ctx, args),
    )


async def issue_refund(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, RefundInput)
    return ctx.backend.issue_refund(
        order_id=args.order_id, amount=parse_amount(args.amount), reason=args.reason, key=_key(ctx, args)
    )


async def close_account(args: BaseModel, ctx: ToolContext) -> dict[str, Any]:
    assert isinstance(args, CloseAccountInput)
    return ctx.backend.close_account(customer_id=args.customer_id, reason=args.reason, key=_key(ctx, args))


def build_registry() -> ToolRegistry:
    return ToolRegistry(
        [
            ToolSpec(
                "search_knowledge_base",
                "Search the support policy knowledge base. Returns chunks with ids to cite as [chunk-id].",
                SearchInput,
                "read",
                "read",
                Role.VIEWER,
                never,
                search_knowledge_base,
            ),
            ToolSpec(
                "get_customer",
                "Look up a customer by id (CUS-0001) or by an email placeholder such as [EMAIL_1]. "
                "Contact details come back masked.",
                CustomerInput,
                "read",
                "personal_data",
                Role.AGENT,
                never,
                get_customer,
            ),
            ToolSpec(
                "get_order",
                "Look up an order by id (ORD-100231): status, items, total and amount already refunded.",
                OrderInput,
                "read",
                "personal_data",
                Role.AGENT,
                never,
                get_order,
            ),
            ToolSpec(
                "create_ticket",
                "Propose a support ticket for a customer. Priority is low, normal or high.",
                TicketInput,
                "write",
                "low",
                Role.AGENT,
                never,
                create_ticket,
            ),
            ToolSpec(
                "issue_refund",
                'Propose a refund on an order. amount is a decimal string such as "25.00". Refunds above the '
                "approval threshold wait for a team lead.",
                RefundInput,
                "write",
                "money",
                Role.AGENT,
                refund_rule,
                issue_refund,
            ),
            ToolSpec(
                "close_account",
                "Propose closing a customer account. This cannot be undone and always waits for a team lead.",
                CloseAccountInput,
                "write",
                "irreversible",
                Role.AGENT,
                always("irreversible_action"),
                close_account,
            ),
        ]
    )
