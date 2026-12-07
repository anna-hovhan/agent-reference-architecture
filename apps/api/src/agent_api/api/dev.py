"""Local sign-in for AUTH_MODE=dev. This router is mounted only in dev mode, and Settings refuse
dev mode on preview and production deployments, so the endpoint cannot exist there."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, Field

from agent_api.api.errors import ApiError
from agent_api.security.deps import Services
from agent_api.security.rbac import Role

router = APIRouter()


class DevTokenRequest(BaseModel):
    user_id: Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,40}$")]
    role: Role


class DevTokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105 - the OAuth token type, not a secret
    expires_in: int


@router.post("/dev/token", response_model=DevTokenResponse)
async def dev_token(body: DevTokenRequest, services: Services) -> DevTokenResponse:
    issuer = services.dev_issuer
    if issuer is None or services.settings.is_deployed:
        raise ApiError(404, "not_found", "Not found")
    return DevTokenResponse(
        access_token=issuer.issue(body.user_id, body.role.value),
        expires_in=services.settings.dev_token_ttl_seconds,
    )
