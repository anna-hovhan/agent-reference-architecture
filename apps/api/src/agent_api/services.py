"""The objects a request needs, built once per process and shared through `app.state`."""

from __future__ import annotations

from dataclasses import dataclass, field

from agent_api.config import Settings
from agent_api.gateway.budget import DailySpend, RunLimits
from agent_api.gateway.cache import ResponseCache
from agent_api.gateway.gateway import ModelGateway, build_gateway
from agent_api.gateway.pricing import usd_to_micro
from agent_api.security.jwt import DevTokenIssuer, RemoteJWKS, TokenVerifier
from agent_api.security.ratelimit import RateLimiter
from agent_api.storage.kv import InMemoryKeyValueStore, KeyValueStore, UpstashKeyValueStore


@dataclass
class AppServices:
    settings: Settings
    kv: KeyValueStore
    rate_limiter: RateLimiter
    verifier: TokenVerifier | None
    gateway: ModelGateway
    daily_spend: DailySpend
    response_cache: ResponseCache
    dev_issuer: DevTokenIssuer | None = None
    _closers: list[object] = field(default_factory=list)

    async def aclose(self) -> None:
        for obj in self._closers:
            close = getattr(obj, "aclose", None)
            if close is not None:
                await close()

    def run_limits(self) -> RunLimits:
        return RunLimits(
            max_tokens=self.settings.run_max_tokens,
            max_micro_usd=usd_to_micro(self.settings.run_max_usd),
            user_daily_max_micro_usd=usd_to_micro(self.settings.user_daily_max_usd),
        )


def build_kv(settings: Settings) -> KeyValueStore:
    if settings.kv_backend == "upstash":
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
        authorized_parties=settings.oidc_authorized_parties,
        role_claim=settings.oidc_role_claim,
        leeway_seconds=settings.jwt_leeway_seconds,
    )
    return verifier, None, [jwks]


def build_services(
    settings: Settings,
    *,
    kv: KeyValueStore | None = None,
    verifier: TokenVerifier | None = None,
    gateway: ModelGateway | None = None,
) -> AppServices:
    store = kv or build_kv(settings)
    built_verifier, dev_issuer, closers = build_verifier(settings)
    daily = DailySpend(store)
    model_gateway = gateway or build_gateway(settings, daily)
    return AppServices(
        settings=settings,
        kv=store,
        rate_limiter=RateLimiter(store, window_seconds=settings.rate_limit_window_seconds),
        verifier=verifier or built_verifier,
        gateway=model_gateway,
        daily_spend=daily,
        response_cache=ResponseCache(
            store, ttl_seconds=settings.response_cache_ttl_seconds, corpus_version=settings.corpus_version
        ),
        dev_issuer=dev_issuer,
        _closers=[*closers, model_gateway, store],
    )
