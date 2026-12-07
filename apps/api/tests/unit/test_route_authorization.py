"""Each role against each route. Placeholder routes answer 501 once the caller is authorized,
so 501 means "allowed through the perimeter" and 403 means "denied"."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.support.app import bearer
from tests.support.auth import FakeIdentityProvider

ROUTES = [
    ("GET", "/api/me"),
    ("POST", "/api/runs"),
    ("GET", "/api/runs/run_1"),
    ("GET", "/api/approvals"),
    ("POST", "/api/approvals/apr_1/decision"),
    ("GET", "/api/audit"),
]

ALLOWED: dict[str, set[tuple[str, str]]] = {
    "viewer": {("GET", "/api/me"), ("POST", "/api/runs"), ("GET", "/api/runs/run_1")},
    "agent": {("GET", "/api/me"), ("POST", "/api/runs"), ("GET", "/api/runs/run_1")},
    "approver": {
        ("GET", "/api/me"),
        ("POST", "/api/runs"),
        ("GET", "/api/runs/run_1"),
        ("GET", "/api/approvals"),
        ("POST", "/api/approvals/apr_1/decision"),
    },
    "admin": set(ROUTES),
}


@pytest.mark.parametrize("role", list(ALLOWED))
@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_role_route_matrix(
    client: TestClient, idp: FakeIdentityProvider, role: str, method: str, path: str
) -> None:
    token = idp.token(sub=f"user_{role}", role=role)
    response = client.request(method, path, headers=bearer(token))
    if (method, path) in ALLOWED[role]:
        assert response.status_code in (200, 501), response.text
    else:
        assert response.status_code == 403, response.text
        assert response.json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize(("method", "path"), ROUTES)
def test_every_route_needs_a_token(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path).status_code == 401


def test_health_is_public(client: TestClient) -> None:
    assert client.get("/api/health").status_code == 200


def test_openapi_lists_no_unprotected_route(client: TestClient) -> None:
    """A new route without an auth dependency fails this test instead of shipping open."""
    public = {"/api/health", "/api/docs", "/api/openapi.json", "/api/docs/oauth2-redirect"}
    for route in client.app.routes:  # type: ignore[attr-defined]
        path = getattr(route, "path", "")
        if not path.startswith("/api") or path in public:
            continue
        response = client.request(next(iter(route.methods)), path.replace("{", "x").replace("}", ""))
        assert response.status_code == 401, path
