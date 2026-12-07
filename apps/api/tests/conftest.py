from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from agent_api.config import get_settings
from tests.support.app import make_app
from tests.support.auth import FakeIdentityProvider
from tests.support.postgres import database_url  # noqa: F401 - shared fixture


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test reads settings fresh from its own environment."""
    monkeypatch.setenv("APP_ENV", "test")
    for name in ("VERCEL_ENV", "AUTH_MODE", "OIDC_ISSUER", "NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY", "KV_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def idp() -> FakeIdentityProvider:
    return FakeIdentityProvider()


@pytest.fixture
def client(idp: FakeIdentityProvider) -> Iterator[TestClient]:
    with TestClient(make_app(idp)) as test_client:
        yield test_client
