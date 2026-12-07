from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from agent_api.storage.kv import InMemoryKeyValueStore, KeyValueError, UpstashKeyValueStore


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_memory_set_get_delete() -> None:
    kv = InMemoryKeyValueStore()
    assert await kv.get("a") is None
    assert await kv.set("a", "1")
    assert await kv.get("a") == "1"
    await kv.delete("a")
    assert await kv.get("a") is None


async def test_memory_only_if_absent() -> None:
    kv = InMemoryKeyValueStore()
    assert await kv.set("k", "first", only_if_absent=True)
    assert not await kv.set("k", "second", only_if_absent=True)
    assert await kv.get("k") == "first"


async def test_memory_expiry() -> None:
    clock = Clock()
    kv = InMemoryKeyValueStore(clock=clock)
    await kv.set("k", "v", ttl_seconds=10)
    assert await kv.ttl("k") == 10
    clock.now += 10
    assert await kv.get("k") is None
    assert await kv.set("k", "again", only_if_absent=True)


async def test_memory_incr_keeps_first_ttl() -> None:
    clock = Clock()
    kv = InMemoryKeyValueStore(clock=clock)
    assert await kv.incr("c", ttl_seconds=60) == 1
    clock.now += 30
    assert await kv.incr("c", 5, ttl_seconds=60) == 6
    assert await kv.ttl("c") == 30  # the window does not slide
    clock.now += 30
    assert await kv.incr("c", ttl_seconds=60) == 1


class FakeUpstash:
    """Implements the handful of Redis commands the store uses, over the REST shape."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.requests: list[tuple[str, Any]] = []
        self.auth: set[str] = set()

    def run(self, cmd: list[str]) -> Any:
        op, key, *rest = cmd
        if op == "GET":
            return self.data.get(key)
        if op == "SET":
            if "NX" in rest and key in self.data:
                return None
            self.data[key] = rest[0]
            if "EX" in rest:
                self.ttls[key] = int(rest[rest.index("EX") + 1])
            return "OK"
        if op == "INCRBY":
            self.data[key] = str(int(self.data.get(key, "0")) + int(rest[0]))
            return int(self.data[key])
        if op == "EXPIRE":
            if "NX" in rest and key in self.ttls:
                return 0
            self.ttls[key] = int(rest[0])
            return 1
        if op == "TTL":
            return self.ttls.get(key, -1 if key in self.data else -2)
        if op == "DEL":
            self.ttls.pop(key, None)
            return int(self.data.pop(key, None) is not None)
        raise AssertionError(op)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.add(request.headers["authorization"])
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if request.url.path == "/multi-exec":
            return httpx.Response(200, json=[{"result": self.run(c)} for c in body])
        return httpx.Response(200, json={"result": self.run(body)})


@pytest.fixture
def upstash() -> FakeUpstash:
    return FakeUpstash()


def store(fake: FakeUpstash) -> UpstashKeyValueStore:
    return UpstashKeyValueStore(
        "https://kv.example.test", "test-token", key_prefix="t:", transport=httpx.MockTransport(fake.handler)
    )


async def test_upstash_commands(upstash: FakeUpstash) -> None:
    kv = store(upstash)
    assert await kv.set("a", "1", ttl_seconds=30)
    assert await kv.get("a") == "1"
    assert await kv.ttl("a") == 30
    assert not await kv.set("a", "2", only_if_absent=True)
    await kv.delete("a")
    assert await kv.get("a") is None
    assert await kv.ttl("a") is None
    assert upstash.auth == {"Bearer test-token"}
    assert all(body[1].startswith("t:") for path, body in upstash.requests if path == "/")
    await kv.aclose()


async def test_upstash_incr_with_ttl_is_one_transaction(upstash: FakeUpstash) -> None:
    kv = store(upstash)
    assert await kv.incr("c", ttl_seconds=60) == 1
    assert await kv.incr("c", 2, ttl_seconds=60) == 3
    assert upstash.requests[0] == ("/multi-exec", [["INCRBY", "t:c", "1"], ["EXPIRE", "t:c", "60", "NX"]])
    await kv.aclose()


async def test_upstash_errors_are_typed() -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "WRONGPASS"})

    kv = UpstashKeyValueStore("https://kv.example.test", "x", transport=httpx.MockTransport(failing))
    with pytest.raises(KeyValueError, match="401"):
        await kv.get("a")

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    kv = UpstashKeyValueStore("https://kv.example.test", "x", transport=httpx.MockTransport(broken))
    with pytest.raises(KeyValueError, match="ConnectError"):
        await kv.incr("a", ttl_seconds=5)
