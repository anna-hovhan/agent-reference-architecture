"""Plain SQL migrations with a small runner.

    uv run python -m agent_api.storage.migrate            # uses DATABASE_URL

Files in `apps/api/migrations/` run once each, in name order, inside a transaction, and are
recorded in `schema_migrations` with their checksum; a changed file that already ran is an error.
The LangGraph checkpointer's own setup runs last, so no request ever creates tables.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
from pathlib import Path
from typing import Any

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "migrations"
logger = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    pass


def read_migrations(directory: Path) -> list[tuple[str, str]]:
    return sorted((path.name, path.read_text()) for path in directory.glob("*.sql"))


async def apply_migrations(url: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    applied: list[str] = []
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        rows = await (await conn.execute("SELECT name, checksum FROM schema_migrations")).fetchall()
        done: dict[str, str] = {row[0]: row[1] for row in rows}
        files = read_migrations(directory)
        for name, sql in files:
            checksum = hashlib.sha256(sql.encode()).hexdigest()
            if name in done:
                if done[name] != checksum:
                    raise MigrationError(f"{name} changed after it was applied; add a new migration instead")
                continue
            async with conn.transaction():
                await conn.execute(sql.encode())
                await conn.execute(
                    "INSERT INTO schema_migrations (name, checksum) VALUES (%s, %s)", (name, checksum)
                )
            applied.append(name)
            logger.info("migration_applied", extra={"migration": name})
    await setup_checkpointer(url)
    return applied


async def setup_checkpointer(url: str) -> None:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        await saver.setup()


def main(argv: list[str] | None = None) -> int:
    import os

    from agent_api.observability.logging import configure_logging

    configure_logging("INFO")
    args = argv if argv is not None else sys.argv[1:]
    # The direct connection, when Neon provides one: DDL does not belong behind the pooler.
    args = [a for a in args if not a.startswith("--")]
    url = args[0] if args else (os.environ.get("DATABASE_URL_UNPOOLED") or os.environ.get("DATABASE_URL"))
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    applied: list[Any] = asyncio.run(apply_migrations(url))
    print("applied:", ", ".join(applied) if applied else "nothing new")
    if "--no-ingest" not in sys.argv[1:]:
        chunks = asyncio.run(ingest_corpus(url))
        print("knowledge base loaded, corpus version", chunks)
    return 0


async def ingest_corpus(url: str) -> str:
    """Load the seed corpus into `chunks` with the configured embeddings. Upserts, so running it
    again after a corpus change updates the rows."""
    from agent_api.config import Settings
    from agent_api.rag.retrieval import Retriever
    from agent_api.rag.store import PgVectorChunkStore
    from agent_api.services import build_embeddings
    from agent_api.storage.db import make_pool

    embeddings = build_embeddings(Settings())
    pool = make_pool(url, max_size=1)
    await pool.open()
    try:
        return await Retriever(embeddings, PgVectorChunkStore(pool)).ingest()
    finally:
        await pool.close()
        close = getattr(embeddings, "aclose", None)
        if close is not None:
            await close()


if __name__ == "__main__":
    raise SystemExit(main())
