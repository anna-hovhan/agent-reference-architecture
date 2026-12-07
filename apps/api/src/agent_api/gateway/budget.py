"""Run budgets, the per-user daily budget, and the run deadline.

`RunUsage` is plain data (it lives in the graph state and is checkpointed). `RunMeter` wraps it
with the limits for one invocation and is what the gateway checks before and updates after every
model call. The deadline is per invocation: a run resumed after an approval gets a fresh one.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from agent_api.gateway.errors import BudgetExceeded, DeadlineExceeded
from agent_api.gateway.pricing import Usage
from agent_api.storage.kv import KeyValueStore


class CallRecord(BaseModel):
    role: str
    model: str
    stop_reason: str | None
    usage: Usage
    cost_micro_usd: int
    cached_response: bool = False


class RunUsage(BaseModel):
    tokens: int = 0
    cost_micro_usd: int = 0
    calls: list[CallRecord] = Field(default_factory=list)

    def add(self, record: CallRecord) -> None:
        self.tokens += record.usage.total_tokens
        self.cost_micro_usd += record.cost_micro_usd
        self.calls.append(record)


class RunLimits(BaseModel):
    max_tokens: int
    max_micro_usd: int
    user_daily_max_micro_usd: int


class DailySpend:
    """Per-user spend for the current UTC day, as an integer counter in the key-value store."""

    def __init__(self, kv: KeyValueStore, clock: Callable[[], float] = time.time) -> None:
        self._kv = kv
        self._clock = clock

    def _key(self, user_id: str) -> str:
        day = datetime.fromtimestamp(self._clock(), UTC).strftime("%Y-%m-%d")
        return f"spend:{user_id}:{day}"

    async def spent(self, user_id: str) -> int:
        raw = await self._kv.get(self._key(user_id))
        return int(raw) if raw else 0

    async def add(self, user_id: str, micro_usd: int) -> int:
        if micro_usd <= 0:
            return await self.spent(user_id)
        return await self._kv.incr(self._key(user_id), micro_usd, ttl_seconds=2 * 86_400)


class RunMeter:
    def __init__(
        self,
        *,
        run_id: str,
        user_id: str,
        limits: RunLimits,
        usage: RunUsage | None = None,
        deadline_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.run_id = run_id
        self.user_id = user_id
        self.limits = limits
        self.usage = usage or RunUsage()
        self._clock = clock
        self._deadline = clock() + deadline_seconds

    def remaining_seconds(self) -> float:
        return self._deadline - self._clock()

    def check_deadline(self, *, need_seconds: float = 1.0) -> float:
        remaining = self.remaining_seconds()
        if remaining < need_seconds:
            raise DeadlineExceeded("The run reached its time limit", remaining=round(remaining, 2))
        return remaining

    async def check(self, *, tokens_needed: int, micro_usd_needed: int, daily: DailySpend) -> None:
        """Raise BudgetExceeded if a call needing this much could break any limit."""
        tokens_left = self.limits.max_tokens - self.usage.tokens
        if tokens_needed > tokens_left:
            raise BudgetExceeded("run_tokens", needed=tokens_needed, remaining=max(0, tokens_left))
        usd_left = self.limits.max_micro_usd - self.usage.cost_micro_usd
        if micro_usd_needed > usd_left:
            raise BudgetExceeded("run_usd", needed=micro_usd_needed, remaining=max(0, usd_left))
        daily_left = self.limits.user_daily_max_micro_usd - await daily.spent(self.user_id)
        if micro_usd_needed > daily_left:
            raise BudgetExceeded("user_daily_usd", needed=micro_usd_needed, remaining=max(0, daily_left))

    async def record(self, record: CallRecord, daily: DailySpend) -> None:
        self.usage.add(record)
        await daily.add(self.user_id, record.cost_micro_usd)
