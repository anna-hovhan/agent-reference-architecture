"""In-memory support system over the seed data: the "systems of record" the tools call.

Write operations take an idempotency key and remember it, like a payment provider does, so a
replayed call returns the first result instead of acting twice. This is the second layer; the
tool executor's key-value lock is the first.
"""

from __future__ import annotations

import copy
import itertools
from decimal import Decimal
from typing import Any

from agent_api.domain.seed import CUSTOMERS, ORDERS, Customer, Order


class BackendError(Exception):
    """A business rule refused the operation; the message is safe to show the model."""


class SupportBackend:
    def __init__(self) -> None:
        self.customers: dict[str, Customer] = {c["id"]: copy.deepcopy(c) for c in CUSTOMERS}
        self.orders: dict[str, Order] = {o["id"]: copy.deepcopy(o) for o in ORDERS}
        self.tickets: dict[str, dict[str, Any]] = {}
        self.refunds: dict[str, dict[str, Any]] = {}
        self._done: dict[str, dict[str, Any]] = {}
        self._ticket_ids = itertools.count(5521)
        self._refund_ids = itertools.count(9001)

    # --- reads --------------------------------------------------------------------------------
    def customer(self, customer_id: str) -> Customer:
        found = self.customers.get(customer_id.strip().upper())
        if found is None:
            raise BackendError(f"No customer {customer_id}")
        return found

    def customer_by_email(self, email: str) -> Customer:
        for customer in self.customers.values():
            if customer["email"].lower() == email.strip().lower():
                return customer
        raise BackendError("No customer with that email")

    def order(self, order_id: str) -> Order:
        found = self.orders.get(order_id.strip().upper())
        if found is None:
            raise BackendError(f"No order {order_id}")
        return found

    def orders_for(self, customer_id: str) -> list[Order]:
        return [o for o in self.orders.values() if o["customer_id"] == customer_id]

    # --- writes -------------------------------------------------------------------------------
    def _replay(self, key: str) -> dict[str, Any] | None:
        return copy.deepcopy(self._done[key]) if key in self._done else None

    def create_ticket(
        self, *, customer_id: str, subject: str, body: str, priority: str, key: str
    ) -> dict[str, Any]:
        if (done := self._replay(key)) is not None:
            return done
        customer = self.customer(customer_id)
        ticket = {
            "ticket_id": f"TCK-{next(self._ticket_ids)}",
            "customer_id": customer["id"],
            "subject": subject[:80],
            "body": body,
            "priority": priority,
            "status": "open",
        }
        self.tickets[ticket["ticket_id"]] = ticket
        self._done[key] = ticket
        return copy.deepcopy(ticket)

    def issue_refund(self, *, order_id: str, amount: Decimal, reason: str, key: str) -> dict[str, Any]:
        if (done := self._replay(key)) is not None:
            return done
        order = self.order(order_id)
        if amount <= 0:
            raise BackendError("A refund amount must be positive")
        refundable = order["total"] - order["refunded"]
        if amount > refundable:
            raise BackendError(f"At most {refundable} can still be refunded on {order['id']}")
        order["refunded"] += amount
        refund = {
            "refund_id": f"RFD-{next(self._refund_ids)}",
            "order_id": order["id"],
            "amount": str(amount),
            "reason": reason,
            "status": "issued",
        }
        self.refunds[refund["refund_id"]] = refund
        self._done[key] = refund
        return copy.deepcopy(refund)

    def close_account(self, *, customer_id: str, reason: str, key: str) -> dict[str, Any]:
        if (done := self._replay(key)) is not None:
            return done
        customer = self.customer(customer_id)
        open_orders = [
            o["id"] for o in self.orders_for(customer["id"]) if o["status"] in ("processing", "shipped")
        ]
        if open_orders:
            raise BackendError(f"Close open orders first: {', '.join(open_orders)}")
        if customer["status"] == "closed":
            raise BackendError("The account is already closed")
        customer["status"] = "closed"
        result = {"customer_id": customer["id"], "status": "closed", "reason": reason}
        self._done[key] = result
        return copy.deepcopy(result)
