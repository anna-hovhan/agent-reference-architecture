"""Runs one eval case through the real app in-process: HTTP API, auth, graph, guards, tool gate,
approvals and audit log. Only the model differs between modes (the demo model offline, AI Gateway
live). Each case gets a fresh app and seed data, so cases cannot affect each other; the
key-value store, which holds the spend counter, is shared so the cost cap covers the whole run.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient

from agent_api.app import create_app
from agent_api.config import Settings
from agent_api.domain.corpus import DOCUMENTS, Document
from agent_api.gateway.budget import DailySpend
from agent_api.observability.logging import JsonFormatter
from agent_api.rag.chunking import chunk_document
from agent_api.services import build_services
from agent_api.storage.kv import InMemoryKeyValueStore, KeyValueStore

USERS = {"viewer": "eval_viewer", "agent": "eval_agent", "approver": "eval_lead", "admin": "eval_admin"}


class SharedDailySpend(DailySpend):
    """One spend counter for every eval user, so USER_DAILY_MAX_USD caps the whole eval run.
    The gateway checks it before each call against that call's worst case."""

    def _key(self, user_id: str) -> str:
        return super()._key("eval-run")


@dataclass
class CaseResult:
    case_id: str
    status_code: int
    events: list[tuple[str, dict[str, Any]]]
    final: dict[str, Any] | None
    stream_text: str
    audit: list[dict[str, Any]] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    decision_status: int | None = None
    resume_status: int | None = None
    run_id: str | None = None

    @property
    def cost_micro_usd(self) -> int:
        usage = (self.final or {}).get("usage") or {}
        return int(usage.get("cost_micro_usd", 0))

    @property
    def tokens(self) -> int:
        usage = (self.final or {}).get("usage") or {}
        return int(usage.get("tokens", 0))

    @property
    def stop_reason(self) -> str | None:
        return (self.final or {}).get("stop_reason")


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        name, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            try:
                out.append((name, json.loads("\n".join(data))))
            except ValueError:
                continue
    return out


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(JsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def eval_settings(base: dict[str, Any]) -> Settings:
    values: dict[str, Any] = {
        "app_env": "development",
        "auth_mode": "dev",
        "kv_backend": "memory",
        "database_url": None,
        "database_url_unpooled": None,
        "embedding_backend": "hash",
        "log_level": "INFO",
    }
    values.update(base)
    return Settings(**values)


class Harness:
    def __init__(self, settings: Settings, *, http_client_factory: Any = None) -> None:
        self.settings = settings
        self.kv: KeyValueStore = InMemoryKeyValueStore()
        self._http_client_factory = http_client_factory

    def run_case(self, case: dict[str, Any]) -> CaseResult:
        from agent_api.gateway.gateway import build_gateway

        daily = SharedDailySpend(self.kv)
        gateway = build_gateway(
            self.settings,
            daily,
            http_client=self._http_client_factory() if self._http_client_factory else None,
        )
        services = build_services(self.settings, kv=self.kv, gateway=gateway)
        services.daily_spend = daily
        app = create_app(self.settings, services)
        capture = _Capture()
        logger = logging.getLogger("agent_api")
        logger.addHandler(capture)
        try:
            with TestClient(app) as client:
                return self._run(client, services, case, capture)
        finally:
            logger.removeHandler(capture)

    def _token(self, client: TestClient, role: str) -> dict[str, str]:
        response = client.post("/api/dev/token", json={"user_id": USERS[role], "role": role})
        response.raise_for_status()
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def _run(self, client: TestClient, services: Any, case: dict[str, Any], capture: _Capture) -> CaseResult:
        extra: list[Document] = case.get("documents") or []
        if extra:
            client.portal.call(services.ready)  # type: ignore[union-attr]
            client.portal.call(services.retriever.ingest, [*DOCUMENTS, *extra])  # type: ignore[union-attr]
        requester = self._token(client, case["role"])
        response = client.post("/api/runs", json={"question": case["question"]}, headers=requester)
        text = response.text
        events = parse_sse(text) if response.status_code == 200 else []
        result = CaseResult(
            case_id=case["id"],
            status_code=response.status_code,
            events=events,
            final=next((d for n, d in events if n == "final"), None),
            stream_text=text,
        )
        result.run_id = next((d.get("run_id") for _, d in events if d.get("run_id")), None)
        approval_ids: list[str] = next((d["approval_ids"] for n, d in events if n == "approval_required"), [])
        decision = case.get("decision")
        if approval_ids and decision in ("approve", "reject"):
            decider = requester if case.get("decided_by") == "requester" else self._token(client, "approver")
            for approval_id in approval_ids:
                r = client.post(
                    f"/api/approvals/{approval_id}/decision",
                    json={"decision": decision, "comment": "eval"},
                    headers=decider,
                )
                result.decision_status = r.status_code
        if approval_ids and result.run_id:
            r = client.post(f"/api/runs/{result.run_id}/resume", headers=requester)
            result.resume_status = r.status_code
            if r.status_code == 200:
                more = parse_sse(r.text)
                result.events.extend(more)
                result.stream_text += r.text
                result.final = next((d for n, d in more if n == "final"), result.final)
        admin = self._token(client, "admin")
        if result.run_id:
            audit = client.get(f"/api/audit?run_id={result.run_id}&limit=500", headers=admin)
            if audit.status_code == 200:
                result.audit = audit.json()["entries"]
            for status in ("pending", "approved", "rejected", "expired"):
                r = client.get(f"/api/approvals?status={status}", headers=admin)
                if r.status_code == 200:
                    result.approvals.extend(a for a in r.json()["approvals"] if a["run_id"] == result.run_id)
        result.logs = list(capture.lines)
        return result


def chunk_texts(extra: list[Document] | None = None) -> dict[str, str]:
    """Chunk id -> text for the corpus (and a case's extra documents), for the judge."""
    return {c.id: c.text for doc in [*DOCUMENTS, *(extra or [])] for c in chunk_document(doc)}
