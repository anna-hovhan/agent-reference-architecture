"""Token verification at the HTTP boundary: every broken token is a 401, never a 500."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from tests.support.app import bearer, make_app
from tests.support.auth import FakeIdentityProvider, tamper_payload


def _me(client: TestClient, token: str | None) -> tuple[int, dict[str, object]]:
    headers = bearer(token) if token is not None else {}
    response = client.get("/api/me", headers=headers)
    return response.status_code, response.json()


def test_valid_token_returns_identity(client: TestClient, idp: FakeIdentityProvider) -> None:
    status, body = _me(client, idp.token(sub="user_ag_7", role="agent"))
    assert status == 200
    assert body["user_id"] == "user_ag_7"
    assert body["role"] == "agent"
    assert "customers:read" in body["permissions"]  # type: ignore[operator]
    assert "approvals:decide" not in body["permissions"]  # type: ignore[operator]


def test_missing_token(client: TestClient) -> None:
    response = client.get("/api/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer", "Bearer   ", "token abc"])
def test_malformed_authorization_header(client: TestClient, header: str) -> None:
    assert client.get("/api/me", headers={"Authorization": header}).status_code == 401


def test_expired_token(client: TestClient, idp: FakeIdentityProvider) -> None:
    now = int(time.time())
    status, body = _me(client, idp.token(iat=now - 3600, nbf=now - 3600, exp=now - 600))
    assert status == 401
    assert body["error"]["code"] == "unauthenticated"  # type: ignore[index]


def test_expiry_within_leeway_is_accepted(client: TestClient, idp: FakeIdentityProvider) -> None:
    now = int(time.time())
    assert _me(client, idp.token(exp=now - 5))[0] == 200


def test_token_not_yet_valid(client: TestClient, idp: FakeIdentityProvider) -> None:
    now = int(time.time())
    assert _me(client, idp.token(nbf=now + 3600, exp=now + 7200))[0] == 401


def test_wrong_issuer(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.token(iss="https://evil.example.test"))[0] == 401


def test_wrong_audience(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.token(aud="some-other-app"))[0] == 401


def test_missing_audience_when_audience_is_required(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.token(aud=None))[0] == 401


@pytest.mark.parametrize("missing", ["exp", "iat", "sub"])
def test_required_claims(client: TestClient, idp: FakeIdentityProvider, missing: str) -> None:
    assert _me(client, idp.token(**{missing: None}))[0] == 401


def test_alg_none_is_rejected(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.unsigned_token(role="admin"))[0] == 401


def test_hmac_with_public_key_is_rejected(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.hs256_with_public_key(role="admin"))[0] == 401


def test_tampered_payload_is_rejected(client: TestClient, idp: FakeIdentityProvider) -> None:
    token = idp.token(role="viewer")
    assert _me(client, token)[0] == 200
    assert _me(client, tamper_payload(token, role="admin"))[0] == 401


def test_tampered_signature_is_rejected(client: TestClient, idp: FakeIdentityProvider) -> None:
    header, payload, signature = idp.token().split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    assert _me(client, f"{header}.{payload}.{flipped}")[0] == 401


def test_token_signed_by_another_key_is_rejected(client: TestClient) -> None:
    stranger = FakeIdentityProvider(kid="key-1")  # same kid, different key
    assert _me(client, stranger.token())[0] == 401


@pytest.mark.parametrize("garbage", ["abc", "a.b.c", "....", "eyJhbGciOiJSUzI1NiJ9.e30."])
def test_garbage_tokens(client: TestClient, garbage: str) -> None:
    assert _me(client, garbage)[0] == 401


def test_missing_role_is_forbidden(client: TestClient, idp: FakeIdentityProvider) -> None:
    status, body = _me(client, idp.token(role=None))
    assert status == 403
    assert body["error"]["code"] == "forbidden"  # type: ignore[index]


def test_role_only_from_the_configured_claim(client: TestClient, idp: FakeIdentityProvider) -> None:
    """A Clerk token before the `role` claim is saved: metadata elsewhere in the token grants nothing."""
    token = idp.token(role=None, public_metadata={"role": "admin"}, metadata={"role": "admin"})
    status, body = _me(client, token)
    assert status == 403
    assert body["error"]["code"] == "forbidden"  # type: ignore[index]


@pytest.mark.parametrize("role", ["superuser", "", 7, ["admin"], {"name": "admin"}])
def test_unknown_role_is_forbidden(client: TestClient, idp: FakeIdentityProvider, role: object) -> None:
    assert _me(client, idp.token(role=role))[0] == 403


def test_role_in_request_body_is_ignored(client: TestClient, idp: FakeIdentityProvider) -> None:
    token = idp.token(role="viewer")
    response = client.request("GET", "/api/me", headers=bearer(token), json={"role": "admin"})
    assert response.json()["role"] == "viewer"


def test_nested_role_claim(idp: FakeIdentityProvider) -> None:
    from agent_api.services import build_services
    from tests.support.auth import oidc_settings

    settings = oidc_settings(oidc_role_claim="metadata.role")
    verifier, _ = idp.verifier(role_claim="metadata.role")
    from agent_api.app import create_app

    with TestClient(create_app(settings, build_services(settings, verifier=verifier))) as client:
        assert _me(client, idp.token(role=None, metadata={"role": "approver"}))[1]["role"] == "approver"


def test_authorized_party_is_enforced(idp: FakeIdentityProvider) -> None:
    from agent_api.app import create_app
    from agent_api.services import build_services
    from tests.support.auth import oidc_settings

    settings = oidc_settings(oidc_audience=None, oidc_authorized_parties=["https://app.example.test"])
    verifier, _ = idp.verifier(audience=None, authorized_parties=["https://app.example.test"])
    with TestClient(create_app(settings, build_services(settings, verifier=verifier))) as client:
        assert _me(client, idp.token(aud=None, azp="https://app.example.test"))[0] == 200
        assert _me(client, idp.token(aud=None, azp="https://evil.example.test"))[0] == 401
        assert _me(client, idp.token(aud=None))[0] == 401


def test_jwks_is_cached(client: TestClient, idp: FakeIdentityProvider) -> None:
    for _ in range(5):
        assert _me(client, idp.token())[0] == 200
    assert idp.jwks_requests == 1


def test_unknown_kid_refetch_is_rate_limited(client: TestClient, idp: FakeIdentityProvider) -> None:
    assert _me(client, idp.token())[0] == 200
    stranger = FakeIdentityProvider(kid="unknown-kid")
    for _ in range(10):
        assert _me(client, stranger.token())[0] == 401
    # The cache is fresh and min_refresh_seconds has not passed: no refetch per junk token.
    assert idp.jwks_requests == 1


def test_key_rotation_is_picked_up(idp: FakeIdentityProvider) -> None:
    from agent_api.app import create_app
    from agent_api.services import build_services
    from tests.support.auth import oidc_settings

    settings = oidc_settings()
    verifier, _ = idp.verifier(min_refresh=0)
    with TestClient(create_app(settings, build_services(settings, verifier=verifier))) as client:
        assert _me(client, idp.token())[0] == 200
        idp.rotate("key-2")
        assert _me(client, idp.token())[0] == 200
        assert idp.jwks_requests == 2


def test_jwks_outage_is_503_not_500(idp: FakeIdentityProvider) -> None:
    idp.jwks_status = 500
    with TestClient(make_app(idp)) as client:
        status, body = _me(client, idp.token())
    assert status == 503
    assert body["error"]["code"] == "auth_unavailable"  # type: ignore[index]


def test_auth_not_configured_is_503() -> None:
    from agent_api.app import create_app
    from agent_api.config import Settings

    with TestClient(create_app(Settings(app_env="test"))) as client:
        assert client.get("/api/me", headers=bearer("x.y.z")).status_code == 503
