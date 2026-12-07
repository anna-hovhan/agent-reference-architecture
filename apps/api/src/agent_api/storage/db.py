"""Postgres connection pool sized for serverless functions.

A function instance handles requests concurrently on Fluid compute but may be frozen between
them, so the pool starts empty, stays small, and drops idle connections quickly. Neon's pooled
connection string (`-pooler` host) is the expected DATABASE_URL; with it, server-side prepared
statements are off (`prepare_threshold=None`), as PgBouncer in transaction mode requires.
"""

from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


def make_pool(url: str, *, max_size: int = 4) -> AsyncConnectionPool[Any]:
    return AsyncConnectionPool(
        conninfo=url,
        min_size=0,
        max_size=max_size,
        max_idle=30.0,
        timeout=10.0,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
    )
