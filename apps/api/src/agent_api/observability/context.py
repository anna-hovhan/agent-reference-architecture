"""Per-request context carried in context variables, so log lines can include it."""

from __future__ import annotations

from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
run_id_var: ContextVar[str | None] = ContextVar("run_id", default=None)
# The deployment's OIDC token, which Vercel adds to each request as `x-vercel-oidc-token`. Used
# only to authenticate to AI Gateway; never logged.
vercel_oidc_token_var: ContextVar[str | None] = ContextVar("vercel_oidc_token", default=None)
