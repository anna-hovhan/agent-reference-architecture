from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from agent_api.security.deps import CurrentPrincipal

router = APIRouter()


class MeResponse(BaseModel):
    user_id: str
    role: str
    permissions: list[str]


@router.get("/me", response_model=MeResponse)
async def me(principal: CurrentPrincipal) -> MeResponse:
    return MeResponse(
        user_id=principal.user_id,
        role=principal.role.value,
        permissions=sorted(p.value for p in principal.permissions),
    )
