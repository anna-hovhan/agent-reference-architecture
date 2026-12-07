"""Real Postgres for tests: TEST_DATABASE_URL if set, else an embedded server (pgserver, a dev
dependency that ships Postgres 16 with pgvector). Tests skip when neither is available."""

from __future__ import annotations

import atexit
import os
import secrets
import shutil
import tempfile
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from psycopg import sql

_server: Any = None


def server_url() -> str | None:
    global _server
    if url := os.environ.get("TEST_DATABASE_URL"):
        return url
    if _server is None:
        try:
            import pgserver

            directory = tempfile.mkdtemp(prefix="pgtest-")
            _server = pgserver.get_server(directory, cleanup_mode="stop")
            atexit.register(shutil.rmtree, directory, ignore_errors=True)
        except Exception:
            _server = False  # any failure means: no embedded Postgres on this machine
    return _server.get_uri() if _server else None


def _with_db(url: str, name: str) -> str:
    base, _, query = url.partition("?")
    head = base.rsplit("/", 1)[0]
    return f"{head}/{name}" + (f"?{query}" if query else "")


@pytest.fixture
def database_url() -> Iterator[str]:
    url = server_url()
    if url is None:
        pytest.skip("no Postgres: set TEST_DATABASE_URL or install pgserver")
    name = f"t_{secrets.token_hex(6)}"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield _with_db(url, name)
    finally:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
