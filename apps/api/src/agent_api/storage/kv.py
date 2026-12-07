"""Key-value store used for rate limits, budget counters, the response cache and idempotency.

Two implementations share one interface: an in-memory store for tests and local runs, and an
Upstash Redis store over its REST API for deployments (serverless functions cannot keep a TCP
connection pool between invocations, and the REST API needs none).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx


class KeyValueError(RuntimeError):
    """The store could not complete a command."""


class KeyValueStore(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def set(
        self, key: str, value: str, *, ttl_seconds: int | None = None, only_if_absent: bool = False
    ) -> bool:
        """Store `value`. With `only_if_absent`, returns False and changes nothing if the key exists."""
        ...

    async def incr(self, key: str, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        """Add `amount` and return the new value. The TTL is set only when the key is created."""
        ...

    async def ttl(self, key: str) -> int | None:
        """Seconds until the key expires; None if it does not exist or has no expiry."""
        ...

    async def delete(self, key: str) -> None: ...

    async def aclose(self) -> None: ...


class InMemoryKeyValueStore:
    """Process-local store with expiry. Correct for one process; use Upstash across instances."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._data: dict[str, tuple[str, float | None]] = {}
        self._lock = asyncio.Lock()
        self._clock = clock

    def _live(self, key: str) -> tuple[str, float | None] | None:
        item = self._data.get(key)
        if item is None:
            return None
        _, expires_at = item
        if expires_at is not None and expires_at <= self._clock():
            del self._data[key]
            return None
        return item

    async def get(self, key: str) -> str | None:
        async with self._lock:
            item = self._live(key)
            return item[0] if item else None

    async def set(
        self, key: str, value: str, *, ttl_seconds: int | None = None, only_if_absent: bool = False
    ) -> bool:
        async with self._lock:
            if only_if_absent and self._live(key) is not None:
                return False
            expires_at = self._clock() + ttl_seconds if ttl_seconds else None
            self._data[key] = (value, expires_at)
            return True

    async def incr(self, key: str, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        async with self._lock:
            item = self._live(key)
            if item is None:
                expires_at = self._clock() + ttl_seconds if ttl_seconds else None
                value = amount
            else:
                value = int(item[0]) + amount
                expires_at = item[1]
            self._data[key] = (str(value), expires_at)
            return value

    async def ttl(self, key: str) -> int | None:
        async with self._lock:
            item = self._live(key)
            if item is None or item[1] is None:
                return None
            return max(0, int(item[1] - self._clock() + 0.999))

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._data.pop(key, None)

    async def aclose(self) -> None:
        return None


class UpstashKeyValueStore:
    """Upstash Redis over its REST API (https://upstash.com/docs/redis/features/restapi).

    Each command is a JSON array POSTed to the database URL; `/multi-exec` runs several
    commands as one transaction, which keeps INCRBY and its EXPIRE atomic.
    """

    def __init__(
        self,
        url: str,
        token: str,
        *,
        key_prefix: str = "",
        timeout_seconds: float = 3.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._prefix = key_prefix
        self._client = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout_seconds,
            transport=transport,
        )

    def _k(self, key: str) -> str:
        return self._prefix + key

    async def _command(self, *args: Any) -> Any:
        try:
            response = await self._client.post("/", json=[str(a) for a in args])
        except httpx.HTTPError as exc:
            raise KeyValueError(f"Upstash request failed: {type(exc).__name__}") from exc
        body = response.json() if response.content else {}
        if response.status_code != 200 or "error" in body:
            raise KeyValueError(f"Upstash returned {response.status_code}: {body.get('error', 'no body')}")
        return body.get("result")

    async def _transaction(self, *commands: list[Any]) -> list[Any]:
        payload = [[str(a) for a in command] for command in commands]
        try:
            response = await self._client.post("/multi-exec", json=payload)
        except httpx.HTTPError as exc:
            raise KeyValueError(f"Upstash request failed: {type(exc).__name__}") from exc
        body = response.json() if response.content else None
        if response.status_code != 200 or not isinstance(body, list):
            error = body.get("error") if isinstance(body, dict) else "unexpected body"
            raise KeyValueError(f"Upstash transaction returned {response.status_code}: {error}")
        results: list[Any] = []
        for item in body:
            if "error" in item:
                raise KeyValueError(f"Upstash command failed: {item['error']}")
            results.append(item.get("result"))
        return results

    async def get(self, key: str) -> str | None:
        result = await self._command("GET", self._k(key))
        return None if result is None else str(result)

    async def set(
        self, key: str, value: str, *, ttl_seconds: int | None = None, only_if_absent: bool = False
    ) -> bool:
        args: list[Any] = ["SET", self._k(key), value]
        if ttl_seconds:
            args += ["EX", ttl_seconds]
        if only_if_absent:
            args.append("NX")
        return bool(await self._command(*args) == "OK")

    async def incr(self, key: str, amount: int = 1, *, ttl_seconds: int | None = None) -> int:
        if not ttl_seconds:
            return int(await self._command("INCRBY", self._k(key), amount))
        # EXPIRE ... NX sets the expiry only if the key has none, so a fixed window never slides.
        results = await self._transaction(
            ["INCRBY", self._k(key), amount], ["EXPIRE", self._k(key), ttl_seconds, "NX"]
        )
        return int(results[0])

    async def ttl(self, key: str) -> int | None:
        result = int(await self._command("TTL", self._k(key)))
        return result if result >= 0 else None

    async def delete(self, key: str) -> None:
        await self._command("DEL", self._k(key))

    async def aclose(self) -> None:
        await self._client.aclose()
