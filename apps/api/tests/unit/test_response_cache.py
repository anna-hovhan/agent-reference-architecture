from __future__ import annotations

from agent_api.gateway.cache import CachedAnswer, ResponseCache, normalize_question
from agent_api.storage.kv import InMemoryKeyValueStore

ANSWER = CachedAnswer(
    answer="Refunds take 5 business days.", citations=["doc-1#0"], model="claude-sonnet-5-5"
)


def test_normalization() -> None:
    assert normalize_question("  How long do REFUNDS take?? ") == "how long do refunds take"
    assert normalize_question("How\nlong  do refunds take") == "how long do refunds take"


async def test_miss_then_hit() -> None:
    cache = ResponseCache(InMemoryKeyValueStore(), ttl_seconds=60, corpus_version="1")
    assert await cache.get("How long do refunds take?", "viewer") is None
    await cache.put("How long do refunds take?", "viewer", ANSWER)
    assert await cache.get("how long do refunds take", "viewer") == ANSWER


async def test_key_includes_role_and_corpus_version() -> None:
    kv = InMemoryKeyValueStore()
    cache = ResponseCache(kv, ttl_seconds=60, corpus_version="1")
    await cache.put("refund window", "agent", ANSWER)
    assert await cache.get("refund window", "viewer") is None
    assert await ResponseCache(kv, ttl_seconds=60, corpus_version="2").get("refund window", "agent") is None


async def test_corrupt_entries_are_dropped() -> None:
    kv = InMemoryKeyValueStore()
    cache = ResponseCache(kv, ttl_seconds=60, corpus_version="1")
    await kv.set(cache.key("q", "viewer"), "not json")
    assert await cache.get("q", "viewer") is None
    assert await kv.get(cache.key("q", "viewer")) is None


async def test_entries_expire() -> None:
    now = [0.0]
    cache = ResponseCache(InMemoryKeyValueStore(clock=lambda: now[0]), ttl_seconds=60, corpus_version="1")
    await cache.put("q", "viewer", ANSWER)
    now[0] = 61
    assert await cache.get("q", "viewer") is None
