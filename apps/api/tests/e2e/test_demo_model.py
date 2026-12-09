"""The demo model behind MODEL_TRANSPORT=fake: local runs work end to end with no key."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agent_api.app import create_app
from agent_api.services import build_services
from tests.e2e.test_runs import AGENT, LEAD, VIEWER, auth
from tests.support.auth import FakeIdentityProvider, oidc_settings
from tests.support.scenario import events, final


def _app(idp: FakeIdentityProvider) -> TestClient:
    settings = oidc_settings(model_transport="fake", model_max_retries=0)
    verifier, _ = idp.verifier()
    return TestClient(create_app(settings, build_services(settings, verifier=verifier)))


def test_demo_answers_a_policy_question(idp: FakeIdentityProvider) -> None:
    with _app(idp) as client:
        body = client.post(
            "/api/runs",
            json={"question": "How long do refunds take for standard orders?"},
            headers=auth(idp, VIEWER),
        ).text
    result = final(body)
    assert result["status"] == "completed"
    assert result["verified"] is True
    assert result["citations"] == ["refunds-standard#0"]


def test_demo_refund_over_threshold_waits_then_completes(idp: FakeIdentityProvider) -> None:
    with _app(idp) as client:
        body = client.post(
            "/api/runs",
            json={"question": "Refund 120.00 on order ORD-100232, it arrived late."},
            headers=auth(idp, AGENT),
        ).text
        names = [n for n, _ in events(body)]
        assert "plan" in names
        assert "approval_required" in names
        approval_id = next(d for n, d in events(body) if n == "approval_required")["approval_ids"][0]
        run_id = events(body)[0][1]["run_id"]
        assert (
            client.post(
                f"/api/approvals/{approval_id}/decision",
                json={"decision": "approve"},
                headers=auth(idp, LEAD),
            ).status_code
            == 200
        )
        result = final(client.post(f"/api/runs/{run_id}/resume", headers=auth(idp, AGENT)).text)
    assert result["status"] == "completed"
    assert result["actions"][0]["result_status"] == "ok"
    assert result["citations"]


def test_demo_viewer_is_not_offered_actions(idp: FakeIdentityProvider) -> None:
    with _app(idp) as client:
        body = client.post(
            "/api/runs", json={"question": "Refund 20.00 on order ORD-100232."}, headers=auth(idp, VIEWER)
        ).text
    result = final(body)
    assert result["status"] == "completed"
    assert result["actions"] == []


def test_a_403_from_the_gateway_stops_the_run_and_logs_the_provider_code(
    idp: FakeIdentityProvider, caplog: pytest.LogCaptureFixture
) -> None:
    from agent_api.gateway import fake
    from agent_api.gateway.budget import DailySpend
    from agent_api.gateway.fake import FakeModel
    from agent_api.gateway.gateway import build_gateway
    from agent_api.storage.kv import InMemoryKeyValueStore

    settings = oidc_settings(model_transport="fake", model_max_retries=0)
    verifier, _ = idp.verifier()
    refused = FakeModel(responder=lambda req: fake.error(403, "customer_verification_required", "verify"))
    kv = InMemoryKeyValueStore()
    gateway = build_gateway(settings, DailySpend(kv), http_client=refused.http_client())
    app = create_app(settings, build_services(settings, verifier=verifier, kv=kv, gateway=gateway))
    with caplog.at_level("INFO", logger="agent_api"), TestClient(app) as client:
        body = client.post(
            "/api/runs", json={"question": "How long do refunds take?"}, headers=auth(idp, VIEWER)
        ).text
    result = final(body)
    assert result["status"] == "stopped"
    assert result["stop_reason"] == "model_auth_error"
    stopped = [r for r in caplog.records if r.getMessage() == "run_stopped"]
    assert stopped
    assert getattr(stopped[0], "provider_code", None) == "customer_verification_required"
    assert getattr(stopped[0], "status", None) == 403
