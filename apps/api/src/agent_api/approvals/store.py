"""Approval records and the single-use decision.

`decide` is one atomic step: the record must still be pending, not expired, and the approver
must not be the requester. A second decision on the same record fails, whoever sends it. The
database repeats the requester rule as a CHECK constraint.
"""

# ruff: noqa: S608 - SQL below interpolates only the constant column list _COLUMNS
from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from agent_api.tools.executor import ApprovalGrant

Status = Literal["pending", "approved", "rejected", "expired"]
DecideError = Literal["not_found", "already_decided", "expired", "self_approval"]


def approval_id(run_id: str, call_id: str) -> str:
    return "apr_" + hashlib.sha256(f"{run_id}\x1f{call_id}".encode()).hexdigest()[:20]


class ApprovalRecord(BaseModel):
    id: str
    run_id: str
    call_id: str
    tool: str
    args: dict[str, Any]
    args_digest: str
    reason: str
    evidence: list[str] = Field(default_factory=list)
    requester_id: str
    requester_role: str
    status: Status = "pending"
    approver_id: str | None = None
    comment: str | None = None
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None

    def grant(self) -> ApprovalGrant:
        return ApprovalGrant(
            approval_id=self.id,
            run_id=self.run_id,
            tool=self.tool,
            args_digest=self.args_digest,
            requester_id=self.requester_id,
            approver_id=self.approver_id or "",
            status=self.status,
        )


class DecisionFailed(Exception):
    def __init__(self, code: DecideError, record: ApprovalRecord | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.record = record


def utcnow() -> datetime:
    return datetime.now(UTC)


class ApprovalStore(Protocol):
    async def create_if_absent(self, record: ApprovalRecord) -> ApprovalRecord: ...

    async def get(self, approval_id: str) -> ApprovalRecord | None: ...

    async def for_run(self, run_id: str) -> list[ApprovalRecord]: ...

    async def list(self, *, status: Status | None = None, limit: int = 50) -> list[ApprovalRecord]: ...

    async def decide(
        self, approval_id: str, *, approver_id: str, approve: bool, comment: str | None
    ) -> ApprovalRecord: ...

    async def expire(self, approval_id: str) -> ApprovalRecord | None: ...


class InMemoryApprovalStore:
    def __init__(self, clock: Callable[[], datetime] = utcnow) -> None:
        self._records: dict[str, ApprovalRecord] = {}
        self._lock = asyncio.Lock()
        self._clock = clock

    async def create_if_absent(self, record: ApprovalRecord) -> ApprovalRecord:
        async with self._lock:
            return self._records.setdefault(record.id, record).model_copy()

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        found = self._records.get(approval_id)
        return found.model_copy() if found else None

    async def for_run(self, run_id: str) -> list[ApprovalRecord]:
        return [r.model_copy() for r in self._records.values() if r.run_id == run_id]

    async def list(self, *, status: Status | None = None, limit: int = 50) -> list[ApprovalRecord]:
        rows = [r for r in self._records.values() if status is None or r.status == status]
        return [r.model_copy() for r in sorted(rows, key=lambda r: r.created_at)[:limit]]

    async def decide(
        self, approval_id: str, *, approver_id: str, approve: bool, comment: str | None
    ) -> ApprovalRecord:
        async with self._lock:
            record = self._records.get(approval_id)
            if record is None:
                raise DecisionFailed("not_found")
            if record.status != "pending":
                raise DecisionFailed("already_decided", record.model_copy())
            if record.expires_at <= self._clock():
                raise DecisionFailed("expired", record.model_copy())
            if approver_id == record.requester_id:
                raise DecisionFailed("self_approval", record.model_copy())
            record.status = "approved" if approve else "rejected"
            record.approver_id = approver_id
            record.comment = comment
            record.decided_at = self._clock()
            return record.model_copy()

    async def expire(self, approval_id: str) -> ApprovalRecord | None:
        async with self._lock:
            record = self._records.get(approval_id)
            if record is None or record.status != "pending" or record.expires_at > self._clock():
                return None
            record.status = "expired"
            record.decided_at = self._clock()
            return record.model_copy()


_COLUMNS = (
    "id, run_id, call_id, tool, args, args_digest, reason, evidence, requester_id, requester_role, status,"
    " approver_id, comment, created_at, expires_at, decided_at"
)


class PostgresApprovalStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def _one(self, query: str, params: tuple[Any, ...]) -> ApprovalRecord | None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(query, params)
            row = await cur.fetchone()
        return ApprovalRecord.model_validate(row) if row else None

    async def _exec(self, query: str, params: tuple[Any, ...]) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(query, params)

    async def create_if_absent(self, record: ApprovalRecord) -> ApprovalRecord:
        await self._exec(
            f"INSERT INTO approvals ({_COLUMNS}) VALUES"
            " (%s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (id) DO NOTHING",
            (
                record.id,
                record.run_id,
                record.call_id,
                record.tool,
                json.dumps(record.args),
                record.args_digest,
                record.reason,
                json.dumps(record.evidence),
                record.requester_id,
                record.requester_role,
                record.status,
                record.approver_id,
                record.comment,
                record.created_at,
                record.expires_at,
                record.decided_at,
            ),
        )
        stored = await self.get(record.id)
        if stored is None:
            raise RuntimeError("approval record was not stored")
        return stored

    async def get(self, approval_id: str) -> ApprovalRecord | None:
        return await self._one(f"SELECT {_COLUMNS} FROM approvals WHERE id = %s", (approval_id,))

    async def for_run(self, run_id: str) -> list[ApprovalRecord]:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                f"SELECT {_COLUMNS} FROM approvals WHERE run_id = %s ORDER BY created_at", (run_id,)
            )
            return [ApprovalRecord.model_validate(r) for r in await cur.fetchall()]

    async def list(self, *, status: Status | None = None, limit: int = 50) -> list[ApprovalRecord]:
        query = f"SELECT {_COLUMNS} FROM approvals"
        params: tuple[Any, ...] = ()
        if status is not None:
            query += " WHERE status = %s"
            params = (status,)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(query + " ORDER BY created_at LIMIT %s", (*params, limit))
            return [ApprovalRecord.model_validate(r) for r in await cur.fetchall()]

    async def decide(
        self, approval_id: str, *, approver_id: str, approve: bool, comment: str | None
    ) -> ApprovalRecord:
        updated = await self._one(
            "UPDATE approvals SET status = %s, approver_id = %s, comment = %s, decided_at = now()"
            " WHERE id = %s AND status = 'pending' AND expires_at > now() AND requester_id <> %s"
            f" RETURNING {_COLUMNS}",
            ("approved" if approve else "rejected", approver_id, comment, approval_id, approver_id),
        )
        if updated is not None:
            return updated
        current = await self.get(approval_id)
        if current is None:
            raise DecisionFailed("not_found")
        if current.status != "pending":
            raise DecisionFailed("already_decided", current)
        if current.requester_id == approver_id:
            raise DecisionFailed("self_approval", current)
        raise DecisionFailed("expired", current)

    async def expire(self, approval_id: str) -> ApprovalRecord | None:
        return await self._one(
            "UPDATE approvals SET status = 'expired', decided_at = now()"
            f" WHERE id = %s AND status = 'pending' AND expires_at <= now() RETURNING {_COLUMNS}",
            (approval_id,),
        )


def new_record(
    *,
    run_id: str,
    call_id: str,
    tool: str,
    args: dict[str, Any],
    digest: str,
    reason: str,
    evidence: list[str],
    requester_id: str,
    requester_role: str,
    ttl_seconds: int,
    now: datetime | None = None,
) -> ApprovalRecord:
    created = now or utcnow()
    return ApprovalRecord(
        id=approval_id(run_id, call_id),
        run_id=run_id,
        call_id=call_id,
        tool=tool,
        args=args,
        args_digest=digest,
        reason=reason,
        evidence=evidence,
        requester_id=requester_id,
        requester_role=requester_role,
        created_at=created,
        expires_at=created + timedelta(seconds=ttl_seconds),
    )
