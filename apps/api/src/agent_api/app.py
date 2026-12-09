"""Application factory.

Vercel passes the original request path to the service (a request to `/api/health` arrives as
`/api/health`; the prefix is not stripped), so every router is mounted under `/api`.

Middleware order, outermost first: request context (id + access log), security headers, body
size limit, then FastAPI. So even a 413 carries a request id and the security headers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from agent_api import __version__
from agent_api.api import approvals, audit, dev, health, me, runs
from agent_api.api.errors import install_error_handlers
from agent_api.config import Settings, get_settings
from agent_api.observability.langsmith import configure_langsmith
from agent_api.observability.logging import configure_logging
from agent_api.observability.tracing import configure_tracing, instrument_app, shutdown_tracing
from agent_api.security.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from agent_api.services import AppServices, build_services

API_PREFIX = "/api"


def create_app(settings: Settings | None = None, services: AppServices | None = None) -> FastAPI:
    settings = settings or get_settings()
    if settings.auth_mode == "dev" and settings.is_deployed:  # Settings already refuse this
        raise RuntimeError("AUTH_MODE=dev cannot run on a deployed environment")
    configure_logging(settings.log_level)
    tracing = configure_tracing(settings.service_name, settings.environment)
    configure_langsmith(settings)
    services = services or build_services(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await services.aclose()
        shutdown_tracing()

    show_docs = not settings.is_deployed
    app = FastAPI(
        title="Support Ops Copilot API",
        version=__version__,
        docs_url=f"{API_PREFIX}/docs" if show_docs else None,
        openapi_url=f"{API_PREFIX}/openapi.json" if show_docs else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.services = services
    install_error_handlers(app)

    app.include_router(health.router, prefix=API_PREFIX, tags=["health"])
    app.include_router(me.router, prefix=API_PREFIX, tags=["identity"])
    app.include_router(runs.router, prefix=API_PREFIX)
    app.include_router(approvals.router, prefix=API_PREFIX)
    app.include_router(audit.router, prefix=API_PREFIX)
    if settings.auth_mode == "dev":
        app.include_router(dev.router, prefix=API_PREFIX, tags=["dev"])

    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(SecurityHeadersMiddleware, docs_paths=(f"{API_PREFIX}/docs",))
    app.add_middleware(RequestContextMiddleware)
    if tracing:
        instrument_app(app)
    return app
