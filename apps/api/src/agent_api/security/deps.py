"""FastAPI dependencies for authentication, authorization and per-user rate limits.

Authorization happens here, at the route, and again at the tool gate (tools.policy). The
second check is deliberate: a route that forgets a dependency still cannot run a tool the
caller's role does not allow.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from agent_api.api.errors import ApiError
from agent_api.security.jwt import AuthError
from agent_api.security.principal import Principal
from agent_api.security.rbac import Permission, Role
from agent_api.services import AppServices

logger = logging.getLogger(__name__)


def get_services(request: Request) -> AppServices:
    services: AppServices = request.app.state.services
    return services


Services = Annotated[AppServices, Depends(get_services)]


def client_address(request: Request, services: AppServices) -> str:
    if services.settings.use_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
        real = request.headers.get("x-real-ip")
        if real:
            return real.strip()
    return request.client.host if request.client else "unknown"


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def _rate_limited(retry_after: int, message: str) -> ApiError:
    return ApiError(429, "rate_limited", message, headers={"Retry-After": str(retry_after)})


async def get_principal(request: Request, services: Services) -> Principal:
    settings = services.settings
    limiter = services.rate_limiter
    address = client_address(request, services)

    failures = await limiter.peek("authfail", address, settings.rate_limit_auth_failures)
    if not failures.allowed:
        raise _rate_limited(failures.retry_after_seconds, "Too many failed sign-in attempts")

    if services.verifier is None:
        raise ApiError(503, "auth_not_configured", "Authentication is not configured on this deployment")

    token = _bearer_token(request)
    if token is None:
        raise ApiError(401, "unauthenticated", "Sign in required", headers={"WWW-Authenticate": "Bearer"})
    try:
        principal = await services.verifier.verify(token)
    except AuthError as exc:
        logger.info("auth_failed", extra={"reason": exc.reason})
        if exc.status_code == 401:
            await limiter.hit("authfail", address, settings.rate_limit_auth_failures)
            raise ApiError(
                401,
                "unauthenticated",
                "Invalid or expired token",
                headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
            ) from exc
        if exc.status_code == 403:
            raise ApiError(403, "forbidden", "Your account has no role for this app") from exc
        raise ApiError(
            exc.status_code, "auth_unavailable", "Authentication is temporarily unavailable"
        ) from exc

    quota = await limiter.hit("user", principal.user_id, settings.rate_limit_for(principal.role.value))
    if not quota.allowed:
        raise _rate_limited(quota.retry_after_seconds, "Rate limit reached for your role")
    request.state.principal = principal
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_permission(permission: Permission) -> Callable[..., Awaitable[Principal]]:
    async def dependency(principal: CurrentPrincipal) -> Principal:
        if not principal.has(permission):
            raise ApiError(403, "forbidden", f"Your role cannot use {permission.value}")
        return principal

    return dependency


def require_role(role: Role) -> Callable[..., Awaitable[Principal]]:
    async def dependency(principal: CurrentPrincipal) -> Principal:
        if not principal.role.at_least(role):
            raise ApiError(403, "forbidden", f"This needs the {role.value} role or higher")
        return principal

    return dependency
