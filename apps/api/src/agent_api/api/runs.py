"""POST /runs (SSE), GET /runs, POST /runs/{id}/resume (SSE), GET /runs/{id}."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent_api.api.errors import ApiError
from agent_api.runs.service import RunNotFound, RunNotResumable, RunService, public_view
from agent_api.security.deps import Services, require_permission
from agent_api.security.principal import Principal
from agent_api.security.rbac import Permission

router = APIRouter(tags=["runs"])

SSE_HEADERS = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}


class RunRequest(BaseModel):
    model_config = {"extra": "forbid"}
    question: str = Field(min_length=1, max_length=8_000)


def _stream(body: object) -> StreamingResponse:
    return StreamingResponse(body, media_type="text/event-stream", headers=SSE_HEADERS)  # type: ignore[arg-type]


@router.post("/runs")
async def create_run(
    request: RunRequest,
    services: Services,
    principal: Annotated[Principal, Depends(require_permission(Permission.RUNS_CREATE))],
) -> StreamingResponse:
    return _stream(RunService(services).start(principal, request.question))


@router.get("/runs")
async def list_runs(
    services: Services,
    principal: Annotated[Principal, Depends(require_permission(Permission.RUNS_READ))],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> dict[str, object]:
    """The caller's own runs, newest first, so a requester can find a run again to resume it."""
    return {"runs": await RunService(services).recent(principal, limit=limit)}


@router.post("/runs/{run_id}/resume")
async def resume_run(
    run_id: str,
    services: Services,
    principal: Annotated[Principal, Depends(require_permission(Permission.RUNS_CREATE))],
) -> StreamingResponse:
    runs = RunService(services)
    try:
        values = await runs.check_resumable(run_id, principal)
    except RunNotFound as exc:
        raise ApiError(404, "not_found", "No such run") from exc
    except RunNotResumable as exc:
        raise ApiError(409, exc.reason, "This run cannot be resumed now") from exc
    return _stream(runs.resume(principal, run_id, values))


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    services: Services,
    principal: Annotated[Principal, Depends(require_permission(Permission.RUNS_READ))],
) -> dict[str, object]:
    runs = RunService(services)
    await services.ready()
    try:
        values = await runs.get_owned(run_id, principal)
    except RunNotFound as exc:
        raise ApiError(404, "not_found", "No such run") from exc
    snapshot = await services.graph.aget_state(runs._config(run_id))
    return public_view(values, waiting="approval" in (snapshot.next or ()))
