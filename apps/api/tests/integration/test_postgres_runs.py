"""A run that waits for approval in one app instance and finishes in another, with the Postgres
checkpointer, approval store, audit log and pgvector store on a real Postgres."""

from __future__ import annotations

import asyncio
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from agent_api.domain.backend import SupportBackend
from agent_api.storage.kv import InMemoryKeyValueStore
from agent_api.storage.migrate import apply_migrations, ingest_corpus
from tests.e2e.test_runs import AGENT, LEAD, _over_threshold_run, auth, refund_scenario
from tests.support import seed_pii
from tests.support.auth import FakeIdentityProvider
from tests.support.scenario import final, make_stack

pytestmark = pytest.mark.integration


def test_resume_after_restart_on_postgres(idp: FakeIdentityProvider, database_url: str) -> None:
    asyncio.run(apply_migrations(database_url))
    asyncio.run(ingest_corpus(database_url))
    # Postgres is shared through DATABASE_URL; the key-value store and the support backend stand
    # in for Upstash and the external support system, which are shared the same way.
    shared: dict[str, Any] = {"kv": InMemoryKeyValueStore(), "backend": SupportBackend()}

    first, services, _ = make_stack(idp, refund_scenario("120.00"), database_url=database_url, **dict(shared))
    with TestClient(first) as client:
        run_id, approval_id = _over_threshold_run(client, idp, AGENT)
    assert type(services.checkpointer).__name__ == "AsyncPostgresSaver"

    second, _, _ = make_stack(idp, refund_scenario("120.00"), database_url=database_url, **dict(shared))
    with TestClient(second) as client:
        assert (
            client.get(f"/api/runs/{run_id}", headers=auth(idp, AGENT)).json()["status"]
            == "awaiting_approval"
        )
        # The run index is in Postgres too: the second instance lists the run the first started.
        listed = client.get("/api/runs", headers=auth(idp, AGENT)).json()["runs"]
        assert [(r["run_id"], r["status"]) for r in listed] == [(run_id, "awaiting_approval")]
        decided = client.post(
            f"/api/approvals/{approval_id}/decision", json={"decision": "approve"}, headers=auth(idp, LEAD)
        )
        assert decided.status_code == 200
        result = final(client.post(f"/api/runs/{run_id}/resume", headers=auth(idp, AGENT)).text)
        assert result["status"] == "completed"
        assert result["actions"][0]["result_status"] == "ok"
        assert client.post(f"/api/runs/{run_id}/resume", headers=auth(idp, AGENT)).status_code == 409
    assert len(shared["backend"].refunds) == 1

    with psycopg.connect(database_url) as conn:
        status = conn.execute(
            "SELECT status, approver_id FROM approvals WHERE id = %s", (approval_id,)
        ).fetchone()
        events = [
            r[0] for r in conn.execute("SELECT event FROM audit_log WHERE run_id = %s ORDER BY id", (run_id,))
        ]
        indexed = conn.execute("SELECT user_id FROM runs WHERE run_id = %s", (run_id,)).fetchone()
        checkpoints = conn.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id = %s", (run_id,)
        ).fetchone()
        # The database refuses a self-approval even if the application check were bypassed.
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("UPDATE approvals SET approver_id = requester_id WHERE id = %s", (approval_id,))
    assert status == ("approved", "user_lead_1")
    assert events.count("approval_requested") == 1
    assert "tool_executed" in events
    assert events[-1] == "run_finished"
    assert indexed == ("user_agent_1",)
    assert checkpoints is not None
    assert checkpoints[0] > 0


def test_postgres_rows_hold_no_seeded_pii(idp: FakeIdentityProvider, database_url: str) -> None:
    asyncio.run(apply_migrations(database_url))
    asyncio.run(ingest_corpus(database_url))
    from tests.support.scenario import Scenario

    app, _, _ = make_stack(idp, Scenario(), database_url=database_url)
    question = (
        f"Customer {seed_pii.EMAIL}, card {seed_pii.CARD}, asks how long refunds take for standard orders."
    )
    with TestClient(app) as client:
        response = client.post("/api/runs", json={"question": question}, headers=auth(idp, AGENT))
        assert final(response.text)["status"] == "completed"
    with psycopg.connect(database_url) as conn:
        dump = " ".join(
            str(row)
            for table in ("audit_log", "checkpoints", "checkpoint_writes", "checkpoint_blobs", "approvals")
            for row in conn.execute(f"SELECT * FROM {table}")  # noqa: S608 - fixed table names
        )
    for value in (seed_pii.EMAIL, seed_pii.CARD):
        assert value not in dump
