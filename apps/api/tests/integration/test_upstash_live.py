"""Runs against a real Upstash database only when its REST URL and token are set."""

from __future__ import annotations

import os
import secrets

import pytest

from agent_api.storage.kv import UpstashKeyValueStore

URL = os.environ.get("UPSTASH_REDIS_REST_URL") or os.environ.get("KV_REST_API_URL")
TOKEN = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or os.environ.get("KV_REST_API_TOKEN")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (URL and TOKEN), reason="needs UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN"
    ),
]


async def test_round_trip() -> None:
    assert URL
    assert TOKEN
    kv = UpstashKeyValueStore(URL, TOKEN, key_prefix=f"test:{secrets.token_hex(4)}:")
    try:
        assert await kv.incr("n", ttl_seconds=30) == 1
        assert await kv.incr("n", ttl_seconds=30) == 2
        ttl = await kv.ttl("n")
        assert ttl is not None
        assert 0 < ttl <= 30
        assert await kv.set("once", "1", only_if_absent=True, ttl_seconds=30)
        assert not await kv.set("once", "2", only_if_absent=True, ttl_seconds=30)
    finally:
        await kv.delete("n")
        await kv.delete("once")
        await kv.aclose()
