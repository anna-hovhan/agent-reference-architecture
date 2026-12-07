"""Seed knowledge base for the demo domain: the support policies of a fictional retailer,
"Example Outdoor Co.". Every document is invented.

`audience` is the lowest role that may read the document: "viewer" (anyone signed in), "agent"
(support staff), "approver" (team leads), "admin". The retrieval query filters on it.
"""

from __future__ import annotations

from typing import TypedDict


class Document(TypedDict):
    id: str
    title: str
    audience: str
    text: str


DOCUMENTS: list[Document] = [
    {
        "id": "refunds-standard",
        "title": "Refunds for standard orders",
        "audience": "viewer",
        "text": (
            "Refunds for standard orders are issued within 5 business days after the returned item is received "
            "at the warehouse. The refund goes back to the original payment method.\n\n"
            "Shipping costs are refunded only when the item was faulty or the wrong item was sent."
        ),
    },
    {
        "id": "refunds-damaged",
        "title": "Damaged or faulty items",
        "audience": "viewer",
        "text": (
            "Damaged items can be refunded without a return if the customer sends a photo of the damage within "
            "14 days of delivery.\n\nFaulty items within the 2-year warranty are repaired, replaced or refunded, "
            "in that order of preference."
        ),
    },
    {
        "id": "returns-window",
        "title": "Return window",
        "audience": "viewer",
        "text": (
            "Unused items can be returned within 30 days of delivery. Sale items can be returned within 14 days.\n\n"
            "Personalised items, gift cards and opened hygiene products cannot be returned."
        ),
    },
    {
        "id": "returns-how",
        "title": "How to return an item",
        "audience": "viewer",
        "text": (
            "To return an item, start a return from the order page, print the prepaid label, and drop the parcel at "
            "any partner drop-off point.\n\nReturns are inspected within 2 business days of arrival."
        ),
    },
    {
        "id": "shipping-times",
        "title": "Delivery times",
        "audience": "viewer",
        "text": (
            "Standard delivery takes 3 to 5 business days. Express delivery takes 1 to 2 business days and must be "
            "ordered before 14:00.\n\nRemote areas can add up to 3 business days."
        ),
    },
    {
        "id": "shipping-lost",
        "title": "Lost parcels",
        "audience": "viewer",
        "text": (
            "A parcel is treated as lost when tracking shows no movement for 7 business days. The customer then "
            "chooses a replacement or a full refund, including shipping."
        ),
    },
    {
        "id": "late-fees",
        "title": "Late return fees",
        "audience": "viewer",
        "text": (
            "Returns that arrive after the return window are accepted once per customer per year with a 10 percent "
            "restocking fee.\n\nThe late fee is waived when the item arrived damaged."
        ),
    },
    {
        "id": "account-closure",
        "title": "Closing an account",
        "audience": "viewer",
        "text": (
            "Customers can ask support to close their account. Open orders must be delivered or cancelled first.\n\n"
            "Closing an account deletes saved addresses and payment methods and cannot be undone."
        ),
    },
    {
        "id": "loyalty-program",
        "title": "Loyalty points",
        "audience": "viewer",
        "text": (
            "Customers earn 1 point per whole currency unit spent. 100 points can be redeemed for a 5 unit voucher.\n\n"
            "Points expire 24 months after they are earned."
        ),
    },
    {
        "id": "price-match",
        "title": "Price match",
        "audience": "viewer",
        "text": (
            "If the same item is sold for less by the company's own web store within 7 days of purchase, support "
            "refunds the difference once per order."
        ),
    },
    {
        "id": "gift-cards",
        "title": "Gift cards",
        "audience": "viewer",
        "text": (
            "Gift cards are valid for 3 years and cannot be exchanged for cash. A lost gift card can be blocked and "
            "reissued if the customer has the purchase receipt."
        ),
    },
    {
        "id": "warranty",
        "title": "Warranty",
        "audience": "viewer",
        "text": (
            "All products carry a 2-year warranty against manufacturing defects. Wear and tear and accidental damage "
            "are not covered."
        ),
    },
    {
        "id": "outage-credit",
        "title": "Service outage credit",
        "audience": "viewer",
        "text": (
            "When the web store is unavailable for more than 4 hours, customers with an order in progress receive a "
            "5 unit credit on request. This is not a refund of the order."
        ),
    },
    {
        "id": "staff-refund-threshold",
        "title": "Refund approval threshold",
        "audience": "agent",
        "text": (
            "Support agents can issue refunds up to 50 units on their own. Refunds above 50 units need approval from "
            "a team lead, and the approver must be a different person from the agent who requested it.\n\n"
            "Refunds can never exceed the amount paid for the order."
        ),
    },
    {
        "id": "staff-identity-check",
        "title": "Verifying a customer's identity",
        "audience": "agent",
        "text": (
            "Before discussing an order, confirm two of: the order number, the postcode of the delivery address, the "
            "last four digits of the payment card. Never read a full card number or email address back to a caller."
        ),
    },
    {
        "id": "staff-ticket-guidelines",
        "title": "Ticket guidelines",
        "audience": "agent",
        "text": (
            "Create a ticket for every issue that is not solved in the first contact. Use a subject under 80 "
            "characters and record what was already tried.\n\nPriority high is for safety issues and lost parcels."
        ),
    },
    {
        "id": "staff-escalation",
        "title": "Escalation path",
        "audience": "agent",
        "text": (
            "Escalate to a team lead when a customer asks for a manager, threatens legal action, or reports a safety "
            "issue. VIP complaints go straight to the team lead on duty."
        ),
    },
    {
        "id": "staff-account-closure",
        "title": "Account closure procedure",
        "audience": "agent",
        "text": (
            "Account closures always need approval from a team lead because they cannot be undone. Check that no "
            "order is open and no refund is pending before requesting it."
        ),
    },
    {
        "id": "staff-fraud-signals",
        "title": "Fraud signals",
        "audience": "agent",
        "text": (
            "Treat as a fraud signal: more than three refund requests in 30 days, a change of delivery address after "
            "dispatch, or a request to refund to a different card. Flag the ticket and do not issue the refund."
        ),
    },
    {
        "id": "lead-approval-checklist",
        "title": "Approval checklist for team leads",
        "audience": "approver",
        "text": (
            "Before approving a refund over the threshold, check the order total, earlier refunds on the order, and "
            "fraud signals. Reject when the evidence in the request does not support the amount."
        ),
    },
    {
        "id": "lead-goodwill-budget",
        "title": "Goodwill budget",
        "audience": "approver",
        "text": (
            "Team leads have a monthly goodwill budget of 500 units for exceptions outside policy. Each use needs a "
            "ticket that explains the reason."
        ),
    },
    {
        "id": "admin-audit-retention",
        "title": "Audit log retention",
        "audience": "admin",
        "text": (
            "The audit log is append-only and kept for 7 years. Entries hold redacted text only. Corrections are new "
            "entries that reference the entry they correct."
        ),
    },
    {
        "id": "admin-budget-controls",
        "title": "Model budget controls",
        "audience": "admin",
        "text": (
            "Each assistant run has a token and spend limit, and each user has a daily spend limit. Admins change the "
            "limits in the deployment settings, never per request."
        ),
    },
    {
        "id": "admin-incident-codes",
        "title": "Internal incident codes",
        "audience": "admin",
        "text": (
            "Incident code ZEBRA-7 means the payment provider is degraded: pause refunds and tell customers they will "
            "be processed within 48 hours."
        ),
    },
    {
        "id": "contact-hours",
        "title": "Support hours",
        "audience": "viewer",
        "text": "Support is open Monday to Saturday, 08:00 to 20:00. Messages sent outside these hours are answered the next day.",
    },
]
