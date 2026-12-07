"""Routes whose behaviour arrives in phase 5 (orchestration). Their authorization is final now,
so the perimeter can be tested route by route; each body answers 501 until it is implemented."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from agent_api.api.errors import ApiError
from agent_api.security.deps import require_permission
from agent_api.security.principal import Principal
from agent_api.security.rbac import Permission

router = APIRouter()


def _not_yet() -> ApiError:
    return ApiError(501, "not_implemented", "This endpoint is implemented in a later phase")


@router.post("/runs")
async def create_run(_: Annotated[Principal, Depends(require_permission(Permission.RUNS_CREATE))]) -> None:
    raise _not_yet()


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str, _: Annotated[Principal, Depends(require_permission(Permission.RUNS_READ))]
) -> None:
    raise _not_yet()


@router.get("/approvals")
async def list_approvals(
    _: Annotated[Principal, Depends(require_permission(Permission.APPROVALS_READ))],
) -> None:
    raise _not_yet()


@router.post("/approvals/{approval_id}/decision")
async def decide(
    approval_id: str, _: Annotated[Principal, Depends(require_permission(Permission.APPROVALS_DECIDE))]
) -> None:
    raise _not_yet()


@router.get("/audit")
async def audit(_: Annotated[Principal, Depends(require_permission(Permission.AUDIT_READ))]) -> None:
    raise _not_yet()
