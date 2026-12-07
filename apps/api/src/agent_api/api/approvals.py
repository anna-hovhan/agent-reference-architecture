"""GET /approvals and POST /approvals/{id}/decision.

The decision endpoint needs the approver role (route check), refuses the requester as approver,
and lets a record be decided once. It does not run the action: the requester resumes the run,
and the executor checks the decided record again before the write.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from agent_api.api.errors import ApiError
from agent_api.approvals.store import ApprovalRecord, DecisionFailed
from agent_api.audit.log import AuditEntry, redact_detail
from agent_api.guardrails.pii import mask_text
from agent_api.security.deps import Services, require_permission
from agent_api.security.principal import Principal
from agent_api.security.rbac import Permission

router = APIRouter(tags=["approvals"])

FAILURES: dict[str, tuple[int, str]] = {
    "not_found": (404, "No such approval"),
    "already_decided": (409, "This approval has already been decided"),
    "expired": (410, "This approval has expired"),
    "self_approval": (403, "You cannot approve your own request"),
}


class DecisionRequest(BaseModel):
    model_config = {"extra": "forbid"}
    decision: Literal["approve", "reject"]
    comment: str | None = Field(default=None, max_length=1_000)


def view(record: ApprovalRecord) -> dict[str, Any]:
    data = record.model_dump(mode="json", exclude={"args_digest"})
    data["args"] = redact_detail(record.args)
    return data


@router.get("/approvals")
async def list_approvals(
    services: Services,
    _: Annotated[Principal, Depends(require_permission(Permission.APPROVALS_READ))],
    status: Annotated[Literal["pending", "approved", "rejected", "expired"] | None, Query()] = "pending",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, list[dict[str, Any]]]:
    await services.ready()
    return {"approvals": [view(r) for r in await services.approvals.list(status=status, limit=limit)]}


@router.post("/approvals/{approval_id}/decision")
async def decide(
    approval_id: str,
    body: DecisionRequest,
    services: Services,
    principal: Annotated[Principal, Depends(require_permission(Permission.APPROVALS_DECIDE))],
) -> dict[str, Any]:
    await services.ready()
    comment = mask_text(body.comment, level="full") if body.comment else None
    try:
        record = await services.approvals.decide(
            approval_id, approver_id=principal.user_id, approve=body.decision == "approve", comment=comment
        )
    except DecisionFailed as exc:
        if exc.code == "expired":
            await services.approvals.expire(approval_id)
        status, message = FAILURES[exc.code]
        await services.audit.append(
            AuditEntry(
                run_id=exc.record.run_id if exc.record else None,
                actor_id=principal.user_id,
                actor_role=principal.role.value,
                event="approval_decision_refused",
                detail={"approval_id": approval_id, "reason": exc.code},
            )
        )
        raise ApiError(status, exc.code, message) from exc
    await services.audit.append(
        AuditEntry(
            run_id=record.run_id,
            actor_id=principal.user_id,
            actor_role=principal.role.value,
            event="approval_decided",
            detail={
                "approval_id": record.id,
                "status": record.status,
                "tool": record.tool,
                "comment": comment,
            },
        )
    )
    return view(record)
