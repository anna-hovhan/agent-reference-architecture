"""Application factory.

Vercel passes the original request path to the service (a request to `/api/health` arrives as
`/api/health`; the prefix is not stripped), so every router is mounted under `/api`.
"""

from __future__ import annotations

from fastapi import FastAPI

from agent_api import __version__
from agent_api.api import health

API_PREFIX = "/api"


def create_app() -> FastAPI:
    app = FastAPI(
        title="Support Ops Copilot API",
        version=__version__,
        docs_url=f"{API_PREFIX}/docs",
        openapi_url=f"{API_PREFIX}/openapi.json",
        redoc_url=None,
    )
    app.include_router(health.router, prefix=API_PREFIX, tags=["health"])
    return app
