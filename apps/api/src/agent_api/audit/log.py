"""Append-only audit log.

Every entry passes through `redact_detail` before it is stored, so the log holds redacted text
only, whatever a caller hands it. Postgres refuses UPDATE and DELETE on the table (trigger in
migrations/0002_audit_log.sql).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field

from agent_api.guardrails.pii import mask_text


class AuditEntry(BaseModel):
    run_id: str | None
    actor_id: str
    actor_role: str
    event: str
    detail: dict[str, Any] = Field(default_factory=dict)
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    id: int | None = None


def redact_detail(value: Any) -> Any:
    if isinstance(value, str):
        return mask_text(value, level="full")
    if isinstance(value, dict):
        return {str(k): redact_detail(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [redact_detail(v) for v in value]
    if isinstance(value, int | float | bool) or value is None:
        return value
    return mask_text(str(value), level="full")


class AuditLog(Protocol):
    async def append(self, entry: AuditEntry) -> AuditEntry: ...

    async def list(self, *, run_id: str | None = None, limit: int = 100) -> list[AuditEntry]: ...


class InMemoryAuditLog:
    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []

    async def append(self, entry: AuditEntry) -> AuditEntry:
        stored = entry.model_copy(
            update={"detail": redact_detail(entry.detail), "id": len(self._entries) + 1}
        )
        self._entries.append(stored)
        return stored

    async def list(self, *, run_id: str | None = None, limit: int = 100) -> list[AuditEntry]:
        rows = [e for e in self._entries if run_id is None or e.run_id == run_id]
        return [e.model_copy() for e in rows[-limit:]]


class PostgresAuditLog:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def append(self, entry: AuditEntry) -> AuditEntry:
        detail = redact_detail(entry.detail)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO audit_log (at, run_id, actor_id, actor_role, event, detail)"
                " VALUES (%s, %s, %s, %s, %s, %s::jsonb) RETURNING id",
                (entry.at, entry.run_id, entry.actor_id, entry.actor_role, entry.event, json.dumps(detail)),
            )
            row = await cur.fetchone()
        return entry.model_copy(update={"detail": detail, "id": row["id"]})

    async def list(self, *, run_id: str | None = None, limit: int = 100) -> list[AuditEntry]:
        query = "SELECT * FROM audit_log"
        params: tuple[Any, ...] = ()
        if run_id is not None:
            query += " WHERE run_id = %s"
            params = (run_id,)
        query += " ORDER BY id DESC LIMIT %s"
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(query, (*params, limit))
            rows = await cur.fetchall()
        return [AuditEntry.model_validate(row) for row in reversed(rows)]
