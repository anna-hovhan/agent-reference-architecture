from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent_api.app import create_app
from agent_api.config import get_settings


def test_health_is_served_under_api_prefix() -> None:
    client = TestClient(create_app())
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "agent-api",
        "version": "0.1.0",
        "environment": "test",
    }


def test_unprefixed_path_is_not_routed() -> None:
    # Vercel does not strip /api, so the app must not answer on the bare path.
    assert TestClient(create_app()).get("/health").status_code == 404


def test_environment_follows_vercel_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV")
    monkeypatch.setenv("VERCEL_ENV", "preview")
    # A deployment needs its shared stores configured (nothing connects until first use).
    monkeypatch.setenv("KV_REST_API_URL", "https://kv.example.com")
    monkeypatch.setenv("KV_REST_API_TOKEN", "test-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pw@db.example.com/app")
    get_settings.cache_clear()
    assert TestClient(create_app()).get("/api/health").json()["environment"] == "preview"


def test_entrypoint_exports_app() -> None:
    import main

    assert main.app.title == "Support Ops Copilot API"
