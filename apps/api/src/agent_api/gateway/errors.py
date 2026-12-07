"""Typed gateway errors. Graph nodes catch `GatewayError` subclasses and end the run with a
recorded reason; none of them may surface to the user as a 500."""

from __future__ import annotations


class GatewayError(Exception):
    """Base class. `reason` is a stable code recorded in the run and the audit log."""

    reason = "model_error"

    def __init__(self, message: str = "", **details: object) -> None:
        super().__init__(message or self.reason)
        self.details = details


class BudgetExceeded(GatewayError):
    """A run or daily budget would be exceeded. `limit` names which one."""

    reason = "budget_exceeded"

    def __init__(self, limit: str, *, needed: int, remaining: int) -> None:
        super().__init__(f"{limit} budget reached", limit=limit, needed=needed, remaining=remaining)
        self.limit = limit
        self.needed = needed
        self.remaining = remaining


class DeadlineExceeded(GatewayError):
    reason = "deadline_exceeded"


class ModelRefused(GatewayError):
    """stop_reason "refusal": the model declined. Category and explanation come from stop_details."""

    reason = "model_refused"

    def __init__(self, category: str | None, explanation: str | None) -> None:
        super().__init__("The model declined this request", category=category)
        self.category = category
        self.explanation = explanation


class OutputTruncated(GatewayError):
    """stop_reason "max_tokens" or "model_context_window_exceeded": the output is incomplete."""

    reason = "output_truncated"

    def __init__(self, stop_reason: str, partial_text: str) -> None:
        super().__init__(f"Model output stopped early ({stop_reason})", stop_reason=stop_reason)
        self.stop_reason = stop_reason
        self.partial_text = partial_text


class StructuredOutputInvalid(GatewayError):
    reason = "structured_output_invalid"


class GatewayRateLimited(GatewayError):
    reason = "model_rate_limited"


class GatewayUnavailable(GatewayError):
    reason = "model_unavailable"


class GatewayAuthError(GatewayError):
    reason = "model_auth_error"


class GatewayRequestError(GatewayError):
    reason = "model_request_error"


class ProviderBudgetReached(GatewayError):
    """AI Gateway answered 402: the team's gateway budget or credits are used up."""

    reason = "provider_budget_reached"
