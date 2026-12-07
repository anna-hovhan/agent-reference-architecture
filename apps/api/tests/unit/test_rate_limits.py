from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent_api.security.ratelimit import RateLimiter
from agent_api.storage.kv import InMemoryKeyValueStore
from tests.support.app import bearer, make_app
from tests.support.auth import FakeIdentityProvider


def test_per_user_limit_returns_429_with_retry_after(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_viewer=3)) as client:
        token = idp.token(sub="user_v", role="viewer")
        statuses = [client.get("/api/me", headers=bearer(token)).status_code for _ in range(4)]
        assert statuses == [200, 200, 200, 429]
        limited = client.get("/api/me", headers=bearer(token))
        assert limited.status_code == 429
        assert 1 <= int(limited.headers["retry-after"]) <= 60
        assert limited.json()["error"]["code"] == "rate_limited"


def test_limits_are_per_role(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_viewer=2, rate_limit_admin=5)) as client:
        viewer, admin = idp.token(sub="v1", role="viewer"), idp.token(sub="a1", role="admin")
        assert [client.get("/api/me", headers=bearer(viewer)).status_code for _ in range(3)][-1] == 429
        assert all(client.get("/api/me", headers=bearer(admin)).status_code == 200 for _ in range(5))


def test_limits_are_per_user(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_agent=1)) as client:
        assert client.get("/api/me", headers=bearer(idp.token(sub="u1"))).status_code == 200
        assert client.get("/api/me", headers=bearer(idp.token(sub="u1"))).status_code == 429
        assert client.get("/api/me", headers=bearer(idp.token(sub="u2"))).status_code == 200


def test_failed_auth_attempts_are_limited_per_address(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_auth_failures=3)) as client:
        for _ in range(3):
            assert client.get("/api/me", headers=bearer("bad.token.here")).status_code == 401
        # Even a valid token is turned away until the window passes: guessing is slowed.
        blocked = client.get("/api/me", headers=bearer(idp.token()))
        assert blocked.status_code == 429
        assert "retry-after" in blocked.headers


def test_proxy_headers_pick_the_client_address(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_auth_failures=2, trust_proxy_headers=True)) as client:
        for _ in range(2):
            client.get("/api/me", headers={**bearer("bad"), "x-forwarded-for": "203.0.113.9, 10.0.0.1"})
        assert (
            client.get(
                "/api/me", headers={**bearer(idp.token()), "x-forwarded-for": "203.0.113.9"}
            ).status_code
            == 429
        )
        assert (
            client.get(
                "/api/me", headers={**bearer(idp.token()), "x-forwarded-for": "198.51.100.4"}
            ).status_code
            == 200
        )


def test_proxy_headers_ignored_unless_trusted(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, rate_limit_auth_failures=2, trust_proxy_headers=False)) as client:
        for i in range(2):
            client.get("/api/me", headers={**bearer("bad"), "x-forwarded-for": f"203.0.113.{i}"})
        # Spoofed addresses do not spread the count: all came from the same socket address.
        assert client.get("/api/me", headers=bearer(idp.token())).status_code == 429


async def test_window_resets() -> None:
    now = [1000.0]
    limiter = RateLimiter(InMemoryKeyValueStore(), window_seconds=60, clock=lambda: now[0])
    assert (await limiter.hit("user", "u", 1)).allowed
    blocked = await limiter.hit("user", "u", 1)
    assert not blocked.allowed
    assert blocked.retry_after_seconds == 20  # window started at 960, ends at 1020
    now[0] = 1021.0
    assert (await limiter.hit("user", "u", 1)).allowed


@pytest.mark.parametrize("limit", [1, 5])
async def test_remaining_count(limit: int) -> None:
    limiter = RateLimiter(InMemoryKeyValueStore(), window_seconds=60, clock=lambda: 0.0)
    first = await limiter.hit("s", "x", limit)
    assert first.remaining == limit - 1
