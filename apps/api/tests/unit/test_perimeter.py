"""Request size limit, security headers, request ids, logs and the error envelope."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.support.app import bearer, make_app
from tests.support.auth import FakeIdentityProvider


def test_oversized_body_by_content_length(idp: FakeIdentityProvider) -> None:
    with TestClient(make_app(idp, max_request_bytes=100)) as client:
        response = client.post("/api/runs", headers=bearer(idp.token()), content=b"x" * 101)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["x-request-id"]


def test_oversized_streamed_body(idp: FakeIdentityProvider) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(10):
            yield b"y" * 50

    with TestClient(make_app(idp, max_request_bytes=100)) as client:
        response = client.post(
            "/api/dev-null-does-not-exist", content=chunks(), headers={"content-type": "application/json"}
        )
        # Unknown path never reads the body; a real route that reads it is rejected:
        streamed = client.post(
            "/api/runs",
            content=chunks(),
            headers={**bearer(idp.token()), "content-type": "application/json"},
        )
    assert response.status_code == 404
    assert streamed.status_code in (413, 501)


def test_non_numeric_content_length_is_rejected(idp: FakeIdentityProvider) -> None:
    from agent_api.security.middleware import BodySizeLimitMiddleware

    sent: list[dict[str, object]] = []

    async def app(scope: object, receive: object, send: object) -> None:  # pragma: no cover
        raise AssertionError("must not be called")

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    async def receive() -> dict[str, object]:
        return {"type": "http.request", "body": b""}

    import asyncio

    middleware = BodySizeLimitMiddleware(app, max_bytes=10)  # type: ignore[arg-type]
    asyncio.run(middleware({"type": "http", "headers": [(b"content-length", b"abc")]}, receive, send))  # type: ignore[arg-type]
    assert sent[0]["status"] == 413


@pytest.mark.parametrize("path", ["/api/health", "/api/me", "/api/nope"])
def test_security_headers_on_every_response(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["strict-transport-security"].startswith("max-age=")


def test_request_id_on_every_response(client: TestClient, idp: FakeIdentityProvider) -> None:
    responses = [
        client.get("/api/health"),
        client.get("/api/me"),
        client.get("/api/me", headers=bearer(idp.token(role="viewer"))),
        client.get("/api/audit", headers=bearer(idp.token(role="viewer"))),
        client.get("/api/missing"),
    ]
    ids = [r.headers["x-request-id"] for r in responses]
    assert all(i.startswith("req_") for i in ids)
    assert len(set(ids)) == len(ids)
    for response in responses[1:]:
        if response.headers["content-type"].startswith("application/json") and response.status_code >= 400:
            assert response.json()["error"]["request_id"] == response.headers["x-request-id"]


def test_well_formed_incoming_request_id_is_kept(client: TestClient) -> None:
    response = client.get("/api/health", headers={"x-request-id": "edge-abc12345"})
    assert response.headers["x-request-id"] == "edge-abc12345"


@pytest.mark.parametrize("bad", ["short", "has space in it", "inject\\nline-here", "x" * 200])
def test_malformed_incoming_request_id_is_replaced(client: TestClient, bad: str) -> None:
    response = client.get("/api/health", headers={"x-request-id": bad})
    assert response.headers["x-request-id"].startswith("req_")


def test_log_lines_carry_the_request_id(
    client: TestClient, idp: FakeIdentityProvider, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="agent_api")
    response = client.get("/api/me", headers=bearer("bad.token.x"))
    request_id = response.headers["x-request-id"]
    records = [r for r in caplog.records if r.name.startswith("agent_api")]
    assert {r.getMessage() for r in records} >= {"auth_failed", "request"}
    assert all(getattr(r, "request_id", None) == request_id for r in records)


def test_json_formatter_output(caplog: pytest.LogCaptureFixture) -> None:
    import json

    from agent_api.observability.context import request_id_var
    from agent_api.observability.logging import JsonFormatter

    token = request_id_var.set("req_test123456")
    try:
        record = logging.makeLogRecord(
            {"name": "agent_api.x", "levelname": "INFO", "msg": "hello", "status": 200}
        )
        from agent_api.observability.logging import ContextFilter

        ContextFilter().filter(record)
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id_var.reset(token)
    assert line["request_id"] == "req_test123456"
    assert line["msg"] == "hello"
    assert line["status"] == 200


def test_validation_errors_do_not_echo_values() -> None:
    from agent_api.app import create_app
    from agent_api.config import Settings

    with TestClient(create_app(Settings(app_env="development", auth_mode="dev"))) as client:
        response = client.post("/api/dev/token", json={"user_id": "Secret Value 42", "role": "agent"})
    assert response.status_code == 422
    assert "Secret Value 42" not in response.text
    assert response.json()["error"]["code"] == "invalid_request"


def test_unexpected_errors_are_a_generic_500(idp: FakeIdentityProvider) -> None:
    app = make_app(idp)

    @app.get("/api/boom")
    async def boom() -> None:
        raise ValueError("internal detail that must not leak")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/boom")
    assert response.status_code == 500
    assert "internal detail" not in response.text
    assert response.json()["error"]["code"] == "internal_error"
