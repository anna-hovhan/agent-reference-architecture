from __future__ import annotations

from decimal import Decimal

from agent_api.audit.log import InMemoryAuditLog
from agent_api.domain.backend import SupportBackend
from agent_api.domain.tools import build_registry
from agent_api.rag.embeddings import HashEmbeddings
from agent_api.rag.retrieval import Retriever
from agent_api.rag.store import InMemoryChunkStore
from agent_api.security.principal import Principal
from agent_api.security.rbac import Role
from agent_api.storage.kv import InMemoryKeyValueStore
from agent_api.tools.executor import ToolContext, ToolExecutor


def principal(role: str = "agent", user_id: str | None = None) -> Principal:
    return Principal(user_id=user_id or f"user_{role}", role=Role(role), issuer="test")


async def retriever() -> Retriever:
    r = Retriever(HashEmbeddings(512), InMemoryChunkStore())
    await r.ingest()
    return r


class Kit:
    def __init__(self, r: Retriever) -> None:
        self.backend = SupportBackend()
        self.audit = InMemoryAuditLog()
        self.kv = InMemoryKeyValueStore()
        self.registry = build_registry()
        self.retriever = r
        self.executor = ToolExecutor(
            registry=self.registry, kv=self.kv, audit=self.audit, refund_threshold=Decimal("50")
        )

    def ctx(self, who: Principal, run_id: str = "run_1") -> ToolContext:
        return ToolContext(
            principal=who, run_id=run_id, backend=self.backend, retriever=self.retriever, vault=None
        )


async def kit() -> Kit:
    return Kit(await retriever())
