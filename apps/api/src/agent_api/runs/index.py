"""Which runs a user started, newest first, so a requester can find a run again after an
approver decided (`GET /api/runs`).

The index holds ids only. A run's question, status and actions stay in its checkpoint, the one
place they are written, and the list endpoint reads them from there.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import BaseModel, Field


class RunRef(BaseModel):
    run_id: str
    user_id: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class RunIndex(Protocol):
    async def add(self, ref: RunRef) -> None: ...

    async def recent(self, user_id: str, *, limit: int) -> list[RunRef]: ...


class InMemoryRunIndex:
    def __init__(self) -> None:
        self._refs: list[RunRef] = []

    async def add(self, ref: RunRef) -> None:
        self._refs.append(ref.model_copy())

    async def recent(self, user_id: str, *, limit: int) -> list[RunRef]:
        own = [r for r in self._refs if r.user_id == user_id]
        return [r.model_copy() for r in reversed(own[-limit:])]


class PostgresRunIndex:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def add(self, ref: RunRef) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO runs (run_id, user_id, created_at) VALUES (%s, %s, %s)"
                " ON CONFLICT (run_id) DO NOTHING",
                (ref.run_id, ref.user_id, ref.created_at),
            )

    async def recent(self, user_id: str, *, limit: int) -> list[RunRef]:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "SELECT run_id, user_id, created_at FROM runs WHERE user_id = %s ORDER BY seq DESC LIMIT %s",
                (user_id, limit),
            )
            rows = await cur.fetchall()
        return [RunRef.model_validate(row) for row in rows]
