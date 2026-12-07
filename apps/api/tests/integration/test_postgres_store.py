"""Migrations, the pgvector store and the audit log against a real Postgres (embedded pgserver
locally, TEST_DATABASE_URL elsewhere). Skips when no Postgres is available."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest

from agent_api.audit.log import AuditEntry, PostgresAuditLog
from agent_api.domain.corpus import DOCUMENTS
from agent_api.rag.embeddings import HashEmbeddings
from agent_api.rag.retrieval import Retriever
from agent_api.rag.store import PgVectorChunkStore
from agent_api.security.rbac import Role
from agent_api.storage.db import make_pool
from agent_api.storage.migrate import MIGRATIONS_DIR, MigrationError, apply_migrations
from tests.support import seed_pii

pytestmark = pytest.mark.integration


async def test_migrations_are_applied_once(database_url: str, tmp_path: Path) -> None:
    first = await apply_migrations(database_url)
    assert first == sorted(p.name for p in MIGRATIONS_DIR.glob("*.sql"))
    assert await apply_migrations(database_url) == []
    with psycopg.connect(database_url) as conn:
        tables = {r[0] for r in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert {"chunks", "audit_log", "schema_migrations", "checkpoints", "checkpoint_writes"} <= tables

    changed = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, changed)
    path = changed / "0001_documents_and_chunks.sql"
    path.write_text(path.read_text() + "\n-- edited\n")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        await apply_migrations(database_url, changed)


async def test_pgvector_store_filters_by_role_in_sql(database_url: str) -> None:
    await apply_migrations(database_url)
    pool = make_pool(database_url)
    await pool.open()
    try:
        retriever = Retriever(HashEmbeddings(512), PgVectorChunkStore(pool))
        await retriever.ingest()
        hits = await retriever.search("How long do refunds take for standard orders?", role=Role.VIEWER, k=3)
        assert hits[0].doc_id == "refunds-standard"

        viewer_docs = {d["id"] for d in DOCUMENTS if d["audience"] == "viewer"}
        for doc in (d for d in DOCUMENTS if d["audience"] != "viewer"):
            for phrasing in (doc["text"], doc["title"], doc["id"]):
                found = await retriever.search(phrasing, role=Role.VIEWER, k=10)
                assert {h.doc_id for h in found} <= viewer_docs, phrasing
        admin = await retriever.search("incident code ZEBRA-7", role=Role.ADMIN, k=3)
        assert admin[0].doc_id == "admin-incident-codes"
    finally:
        await pool.close()


async def test_audit_log_is_append_only_and_redacted(database_url: str) -> None:
    await apply_migrations(database_url)
    pool = make_pool(database_url)
    await pool.open()
    try:
        audit = PostgresAuditLog(pool)
        entry = await audit.append(
            AuditEntry(
                run_id="run_1",
                actor_id="user_agent",
                actor_role="agent",
                event="tool_executed",
                detail={"body": f"card {seed_pii.CARD}", "amount": 20},
            )
        )
        rows = await audit.list(run_id="run_1")
        assert [r.id for r in rows] == [entry.id]
        assert seed_pii.CARD not in str(rows[0].detail)
        with psycopg.connect(database_url, autocommit=True) as conn:
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute("UPDATE audit_log SET event = 'x'")
            with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
                conn.execute("DELETE FROM audit_log")
    finally:
        await pool.close()
