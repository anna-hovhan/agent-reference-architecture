"""Configuration checks: dev mode cannot reach a deployment, and the algorithm list is safe."""

from __future__ import annotations

import base64

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_api.app import create_app
from agent_api.config import Settings, issuer_from_clerk_publishable_key
from tests.support.app import bearer


@pytest.mark.parametrize("vercel_env", ["production", "preview"])
def test_dev_auth_is_refused_on_deployments(vercel_env: str) -> None:
    with pytest.raises(ValidationError, match="AUTH_MODE=dev"):
        Settings(auth_mode="dev", vercel_env=vercel_env)


def test_app_env_cannot_mask_a_production_deployment() -> None:
    with pytest.raises(ValidationError):
        Settings(auth_mode="dev", vercel_env="production", app_env="development")


def test_dev_auth_refused_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_MODE", "dev")
    monkeypatch.setenv("VERCEL_ENV", "production")
    with pytest.raises(ValidationError):
        create_app()


@pytest.mark.parametrize("alg", ["none", "None", "HS256", "HS512", "XYZ1"])
def test_unsafe_algorithms_are_refused(alg: str) -> None:
    with pytest.raises(ValidationError):
        Settings(oidc_algorithms=[alg])


def test_oidc_needs_an_audience_or_authorized_party() -> None:
    with pytest.raises(ValidationError, match="OIDC_AUDIENCE"):
        Settings(oidc_issuer="https://idp.example.test")


def test_jwks_must_be_https_when_deployed() -> None:
    with pytest.raises(ValidationError, match="https"):
        Settings(vercel_env="preview", oidc_issuer="http://idp.example.test", oidc_audience="a")


def test_dev_mode_issues_working_tokens() -> None:
    with TestClient(create_app(Settings(app_env="development", auth_mode="dev"))) as client:
        issued = client.post("/api/dev/token", json={"user_id": "dev_admin", "role": "admin"})
        assert issued.status_code == 200
        me = client.get("/api/me", headers=bearer(issued.json()["access_token"]))
        assert me.json() == {
            "user_id": "dev_admin",
            "role": "admin",
            "permissions": sorted(me.json()["permissions"]),
        }
        assert me.json()["role"] == "admin"


def test_dev_token_validates_input() -> None:
    with TestClient(create_app(Settings(app_env="development", auth_mode="dev"))) as client:
        assert client.post("/api/dev/token", json={"user_id": "x", "role": "root"}).status_code == 422
        assert client.post("/api/dev/token", json={"user_id": "A B", "role": "agent"}).status_code == 422


def test_dev_token_endpoint_absent_in_oidc_mode() -> None:
    with TestClient(create_app(Settings(app_env="test"))) as client:
        assert client.post("/api/dev/token", json={"user_id": "x", "role": "admin"}).status_code == 404


def test_dev_tokens_do_not_verify_in_another_process() -> None:
    first = create_app(Settings(app_env="development", auth_mode="dev"))
    second = create_app(Settings(app_env="development", auth_mode="dev"))
    with TestClient(first) as a, TestClient(second) as b:
        token = a.post("/api/dev/token", json={"user_id": "u1", "role": "admin"}).json()["access_token"]
        assert b.get("/api/me", headers=bearer(token)).status_code == 401


def _publishable(host: str, env: str = "test") -> str:
    return f"pk_{env}_" + base64.b64encode(f"{host}$".encode()).decode().rstrip("=")


def test_issuer_derived_from_clerk_publishable_key() -> None:
    assert (
        issuer_from_clerk_publishable_key(_publishable("clerk.example.test")) == "https://clerk.example.test"
    )
    assert (
        issuer_from_clerk_publishable_key(_publishable("x.example.test", "live")) == "https://x.example.test"
    )
    assert issuer_from_clerk_publishable_key("sk_test_abc") is None
    assert issuer_from_clerk_publishable_key("pk_test_!!!") is None


def test_explicit_issuer_wins_over_clerk_key() -> None:
    settings = Settings(
        oidc_issuer="https://idp.example.test/",
        clerk_publishable_key=_publishable("clerk.example.test"),
        oidc_authorized_parties=["https://app.example.test"],
    )
    assert settings.resolved_issuer == "https://idp.example.test"
    assert settings.resolved_jwks_url == "https://idp.example.test/.well-known/jwks.json"
