"""The objects a request needs, built once per process and shared through `app.state`."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from agent_api.approvals.store import ApprovalStore, InMemoryApprovalStore, PostgresApprovalStore
from agent_api.audit.log import AuditLog, InMemoryAuditLog, PostgresAuditLog
from agent_api.config import Settings
from agent_api.domain.backend import SupportBackend
from agent_api.domain.tools import build_registry
from agent_api.gateway.budget import DailySpend, RunLimits
from agent_api.gateway.cache import ResponseCache
from agent_api.gateway.gateway import ModelGateway, build_gateway, credential_provider
from agent_api.gateway.pricing import usd_to_micro
from agent_api.graph.build import build_graph
from agent_api.graph.deps import GraphDeps
from agent_api.guardrails.injection import InjectionScreen
from agent_api.guardrails.input import InputGuard
from agent_api.guardrails.output import OutputGuard
from agent_api.rag.embeddings import Embeddings, GatewayEmbeddings, HashEmbeddings
from agent_api.rag.retrieval import Retriever
from agent_api.rag.store import ChunkStore, InMemoryChunkStore, PgVectorChunkStore
from agent_api.runs.index import InMemoryRunIndex, PostgresRunIndex, RunIndex
from agent_api.security.jwt import DevTokenIssuer, RemoteJWKS, TokenVerifier
from agent_api.security.ratelimit import RateLimiter
from agent_api.storage.db import make_pool
from agent_api.storage.kv import InMemoryKeyValueStore, KeyValueStore, UpstashKeyValueStore
from agent_api.tools.executor import ToolExecutor


@dataclass
class AppServices:
    settings: Settings
    kv: KeyValueStore
    rate_limiter: RateLimiter
    verifier: TokenVerifier | None
    gateway: ModelGateway
    daily_spend: DailySpend
    response_cache: ResponseCache
    retriever: Retriever
    audit: AuditLog
    approvals: ApprovalStore
    runs: RunIndex
    graph_deps: GraphDeps
    graph: Any
    checkpointer: Any
    pool: Any = None
    dev_issuer: DevTokenIssuer | None = None
    _closers: list[object] = field(default_factory=list)
    _ready: bool = False
    _ready_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def ready(self) -> None:
        """Open the database pool and load the in-memory corpus, once, on first use."""
        if self._ready:
            return
        async with self._ready_lock:
            if self._ready:
                return
            if self.pool is not None:
                await self.pool.open()
                if self.checkpointer is None:
                    # Created here because it binds to the running event loop.
                    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

                    self.checkpointer = AsyncPostgresSaver(self.pool)  # tables come from the migrations
                    self.graph = build_graph(self.checkpointer)
            if isinstance(self.retriever.store, InMemoryChunkStore):
                await self.retriever.ingest()
            self._ready = True

    async def aclose(self) -> None:
        for obj in self._closers:
            close = getattr(obj, "aclose", None) or getattr(obj, "close", None)
            if close is not None:
                await close()

    def run_limits(self) -> RunLimits:
        return RunLimits(
            max_tokens=self.settings.run_max_tokens,
            max_micro_usd=usd_to_micro(self.settings.run_max_usd),
            user_daily_max_micro_usd=usd_to_micro(self.settings.user_daily_max_usd),
        )


def build_kv(settings: Settings) -> KeyValueStore:
    if settings.resolved_kv_backend == "upstash":
        if not settings.upstash_rest_url or not settings.upstash_rest_token:
            raise RuntimeError("KV_BACKEND=upstash needs a REST URL and token")
        return UpstashKeyValueStore(
            settings.upstash_rest_url,
            settings.upstash_rest_token.get_secret_value(),
            key_prefix=settings.kv_key_prefix,
        )
    return InMemoryKeyValueStore()


def build_verifier(settings: Settings) -> tuple[TokenVerifier | None, DevTokenIssuer | None, list[object]]:
    if settings.auth_mode == "dev":
        issuer = DevTokenIssuer(ttl_seconds=settings.dev_token_ttl_seconds)
        return issuer.verifier(), issuer, []
    issuer_url = settings.resolved_issuer
    jwks_url = settings.resolved_jwks_url
    if not issuer_url or not jwks_url:
        return None, None, []  # requests that need auth get 503 until OIDC is configured
    jwks = RemoteJWKS(
        jwks_url,
        cache_seconds=settings.jwks_cache_seconds,
        min_refresh_seconds=settings.jwks_min_refresh_seconds,
    )
    verifier = TokenVerifier(
        key_source=jwks,
        issuer=issuer_url,
        algorithms=settings.oidc_algorithms,
        audience=settings.oidc_audience,
        authorized_parties=settings.resolved_authorized_parties,
        role_claim=settings.oidc_role_claim,
        leeway_seconds=settings.jwt_leeway_seconds,
    )
    return verifier, None, [jwks]


def build_embeddings(settings: Settings) -> Embeddings:
    if settings.embedding_backend == "gateway":
        return GatewayEmbeddings(
            base_url=settings.ai_gateway_base_url,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            credential=credential_provider(settings),
        )
    return HashEmbeddings(settings.embedding_dimensions)


def build_services(
    settings: Settings,
    *,
    kv: KeyValueStore | None = None,
    verifier: TokenVerifier | None = None,
    gateway: ModelGateway | None = None,
    checkpointer: Any = None,
    audit: AuditLog | None = None,
    approvals: ApprovalStore | None = None,
    runs: RunIndex | None = None,
    backend: SupportBackend | None = None,
    embeddings: Embeddings | None = None,
) -> AppServices:
    """Arguments other than `settings` let tests share stores between two app instances, as two
    function instances share Postgres and the key-value store."""
    store = kv or build_kv(settings)
    built_verifier, dev_issuer, closers = build_verifier(settings)
    daily = DailySpend(store)
    model_gateway = gateway or build_gateway(settings, daily)
    embedder = embeddings or build_embeddings(settings)

    pool = None
    chunk_store: ChunkStore
    if settings.database_url:
        pool = make_pool(settings.database_url.get_secret_value(), max_size=settings.db_pool_max_size)
        chunk_store = PgVectorChunkStore(pool)
        audit = audit or PostgresAuditLog(pool)
        approvals = approvals or PostgresApprovalStore(pool)
        runs = runs or PostgresRunIndex(pool)
    else:
        chunk_store = InMemoryChunkStore()
        audit = audit or InMemoryAuditLog()
        approvals = approvals or InMemoryApprovalStore()
        runs = runs or InMemoryRunIndex()
        checkpointer = checkpointer or InMemorySaver()

    retriever = Retriever(embedder, chunk_store)
    threshold = Decimal(settings.refund_approval_threshold)
    executor = ToolExecutor(
        registry=build_registry(),
        kv=store,
        audit=audit,
        refund_threshold=threshold,
        idempotency_ttl_seconds=settings.idempotency_ttl_seconds,
    )
    screen = InjectionScreen(model_gateway)
    cache = ResponseCache(
        store, ttl_seconds=settings.response_cache_ttl_seconds, corpus_version=settings.corpus_version
    )
    deps = GraphDeps(
        gateway=model_gateway,
        input_guard=InputGuard(screen, max_chars=settings.max_question_chars),
        screen=screen,
        output_guard=OutputGuard(model_gateway),
        retriever=retriever,
        executor=executor,
        backend=backend or SupportBackend(),
        approvals=approvals,
        audit=audit,
        cache=cache,
        refund_threshold=threshold,
        max_tool_calls=settings.run_max_tool_calls,
        max_revisions=settings.run_max_revisions,
        top_k=settings.retrieval_top_k,
        approval_ttl_seconds=settings.approval_ttl_seconds,
    )
    return AppServices(
        settings=settings,
        kv=store,
        rate_limiter=RateLimiter(store, window_seconds=settings.rate_limit_window_seconds),
        verifier=verifier or built_verifier,
        gateway=model_gateway,
        daily_spend=daily,
        response_cache=cache,
        retriever=retriever,
        audit=audit,
        approvals=approvals,
        runs=runs,
        graph_deps=deps,
        graph=build_graph(checkpointer) if checkpointer is not None else None,
        checkpointer=checkpointer,
        pool=pool,
        dev_issuer=dev_issuer,
        _closers=[*closers, model_gateway, embedder, store, *([pool] if pool is not None else [])],
    )
