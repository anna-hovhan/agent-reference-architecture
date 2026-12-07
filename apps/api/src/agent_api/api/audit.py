"""GET /audit, for admins. Entries were redacted when they were written."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from agent_api.security.deps import Services, require_permission
from agent_api.security.principal import Principal
from agent_api.security.rbac import Permission

router = APIRouter(tags=["audit"])


@router.get("/audit")
async def audit(
    services: Services,
    _: Annotated[Principal, Depends(require_permission(Permission.AUDIT_READ))],
    run_id: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, list[dict[str, Any]]]:
    await services.ready()
    entries = await services.audit.list(run_id=run_id, limit=limit)
    return {"entries": [e.model_dump(mode="json") for e in entries]}
