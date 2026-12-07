"""Fixed-window rate limits over the key-value store.

A fixed window is one INCR per request and one key per caller per window, which keeps the
Upstash cost and latency at a single round trip. The edge rate limit in the Vercel Firewall
(infra/firewall) catches floods before they reach the function; this one enforces per-user and
per-role quotas that need the verified identity.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from agent_api.storage.kv import KeyValueStore


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class RateLimiter:
    def __init__(
        self, kv: KeyValueStore, *, window_seconds: int, clock: Callable[[], float] = time.time
    ) -> None:
        self._kv = kv
        self._window = window_seconds
        self._clock = clock

    def _window_bounds(self) -> tuple[int, int]:
        now = self._clock()
        start = int(now // self._window) * self._window
        retry_after = max(1, int(start + self._window - now + 0.999))
        return start, retry_after

    async def hit(self, scope: str, subject: str, limit: int) -> RateLimitResult:
        """Count one request and say whether it is within `limit` for this window."""
        start, retry_after = self._window_bounds()
        count = await self._kv.incr(f"rl:{scope}:{subject}:{start}", ttl_seconds=self._window + 5)
        allowed = count <= limit
        return RateLimitResult(allowed, limit, max(0, limit - count), retry_after)

    async def peek(self, scope: str, subject: str, limit: int) -> RateLimitResult:
        """Check without counting (used to block callers who already failed too often)."""
        start, retry_after = self._window_bounds()
        raw = await self._kv.get(f"rl:{scope}:{subject}:{start}")
        count = int(raw) if raw else 0
        return RateLimitResult(count < limit, limit, max(0, limit - count), retry_after)
