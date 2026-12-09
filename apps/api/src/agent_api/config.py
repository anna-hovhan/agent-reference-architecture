"""Settings read from the environment.

Every setting has an env var of the same name in upper case (for example `AUTH_MODE`).
Secrets are typed as `SecretStr` so they never appear in a repr or a log line.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from agent_api import __version__

Environment = Literal["development", "test", "preview", "production"]

# Algorithms that can never be accepted for bearer tokens: "none", and HMAC, because an HMAC key
# shared with every verifier could mint tokens, and HS* with a public key is the classic
# algorithm-confusion attack.
FORBIDDEN_JWT_ALGORITHMS = frozenset({"none", "HS256", "HS384", "HS512"})
ALLOWED_JWT_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "EdDSA"}
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # --- deployment -------------------------------------------------------------------------
    # Vercel sets VERCEL_ENV to "production", "preview" or "development". APP_ENV wins locally,
    # but never to weaken a check that depends on a deployed environment (see is_deployed).
    vercel_env: str | None = None
    # Hostnames Vercel sets on every deployment (no scheme). Used only to derive the authorized
    # parties for Clerk tokens when OIDC_AUTHORIZED_PARTIES is not set (see below).
    vercel_url: str | None = None
    vercel_branch_url: str | None = None
    vercel_project_production_url: str | None = None
    app_env: Environment | None = None
    service_name: str = "agent-api"
    log_level: str = "INFO"

    # --- auth -------------------------------------------------------------------------------
    # "oidc": verify tokens from an OIDC issuer (Clerk by default). "dev": sign and verify local
    # tokens with a key pair generated at startup. Dev mode refuses to start on any deployed
    # environment (preview or production).
    auth_mode: Literal["oidc", "dev"] = "oidc"
    oidc_issuer: str | None = None
    # Clerk's Marketplace integration sets this. When OIDC_ISSUER is unset, the issuer is derived
    # from it (a Clerk publishable key encodes the Frontend API host). OIDC_ISSUER always wins.
    clerk_publishable_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CLERK_PUBLISHABLE_KEY", "NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY"),
    )
    # Leave unset to use "<issuer>/.well-known/jwks.json" (Clerk's location).
    oidc_jwks_url: str | None = None
    # At least one of audience / authorized parties must be set in OIDC mode. Clerk session
    # tokens carry the calling app's origin in `azp` and have no `aud` unless a JWT template
    # adds one, so Clerk deployments normally set OIDC_AUTHORIZED_PARTIES.
    oidc_audience: str | None = None
    oidc_authorized_parties: list[str] = Field(default_factory=list)
    oidc_algorithms: list[str] = Field(default_factory=lambda: ["RS256"])
    # Claim that carries the role; a dotted path reads a nested claim ("metadata.role").
    oidc_role_claim: str = "role"
    jwks_cache_seconds: int = 600
    # A token with an unknown key id triggers at most one JWKS refetch per this many seconds.
    jwks_min_refresh_seconds: int = 30
    jwt_leeway_seconds: int = 30
    dev_token_ttl_seconds: int = 3600

    # --- perimeter --------------------------------------------------------------------------
    max_request_bytes: int = 64 * 1024
    rate_limit_window_seconds: int = 60
    rate_limit_viewer: int = 30
    rate_limit_agent: int = 60
    rate_limit_approver: int = 60
    rate_limit_admin: int = 120
    # Failed authentications per client address per window before further attempts get 429.
    rate_limit_auth_failures: int = 20
    # Use x-forwarded-for / x-real-ip for the client address. Only safe behind a proxy that
    # overwrites them (Vercel does); defaults to on when running on Vercel.
    trust_proxy_headers: bool | None = None

    # --- key-value store --------------------------------------------------------------------
    # Unset: Upstash when its REST URL and token are present (the Marketplace integration sets
    # them), otherwise memory. Deployments refuse memory (see _check_deployment_storage).
    kv_backend: Literal["memory", "upstash"] | None = None
    # Vercel's Upstash integration sets KV_REST_API_URL / KV_REST_API_TOKEN; a direct Upstash
    # database uses UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN. Either pair works.
    upstash_rest_url: str | None = Field(
        default=None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_URL", "KV_REST_API_URL")
    )
    upstash_rest_token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_TOKEN")
    )
    kv_key_prefix: str = "sopc:"

    # --- model gateway ----------------------------------------------------------------------
    # "gateway": Vercel AI Gateway (Anthropic Messages API at ai_gateway_base_url).
    # "direct": the Anthropic API. "fake": the scripted offline model (never on a deployment).
    model_transport: Literal["gateway", "direct", "fake"] = "gateway"
    ai_gateway_base_url: str = "https://ai-gateway.vercel.sh"
    # Local runs use an AI Gateway API key; on Vercel the deployment's OIDC token is used.
    ai_gateway_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("AI_GATEWAY_API_KEY", "AI_GATEWAY_KEY")
    )
    vercel_oidc_token: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str | None = None
    # SDK retries (it backs off and honours retry-after); no retry loop is layered on top.
    model_max_retries: int = 2
    # JSON object that overrides entries of the routing table, for example
    # {"research": {"model": "opus", "effort": "high", "max_tokens": 16000}}.
    model_routes: dict[str, dict[str, object]] = Field(default_factory=dict)
    # JSON object that overrides entries of the price table (USD per million tokens).
    model_prices: dict[str, dict[str, str]] = Field(default_factory=dict)
    # Upper bound of the input-token estimate: ask the API (count_tokens) before each call.
    budget_preflight_count_tokens: bool = True

    # --- budgets and run limits ---------------------------------------------------------------
    run_max_tokens: int = 400_000
    run_max_usd: str = "1.00"
    user_daily_max_usd: str = "10.00"
    # Wall-clock limit for one invocation of a run (a resume gets a fresh one). It must stay well
    # under the function's maxDuration: 300 s on the Hobby plan.
    run_deadline_seconds: int = 240
    # The function's maxDuration (300 s on Hobby, up to 800 s on Pro). The deadline must leave at
    # least 20 s of it for streaming the ending and saving the checkpoint.
    function_max_duration_seconds: int = 300
    response_cache_ttl_seconds: int = 3600
    # Bump when the knowledge base changes, so cached answers from the old corpus are not served.
    corpus_version: str = "1"

    # --- database ---------------------------------------------------------------------------
    # Neon's integration sets DATABASE_URL; POSTGRES_URL is the older Vercel Postgres name.
    database_url: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("DATABASE_URL", "POSTGRES_URL")
    )
    # Neon also sets a direct (non-pooled) URL. Migrations and the checkpointer's setup use it,
    # because DDL and advisory locks do not belong behind a transaction-mode pooler.
    database_url_unpooled: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING")
    )
    db_pool_max_size: int = 4

    # --- knowledge base and tools -------------------------------------------------------------
    # "hash": deterministic local embeddings (tests, offline). "gateway": AI Gateway embeddings.
    embedding_backend: Literal["hash", "gateway"] = "hash"
    embedding_model: str = "openai/text-embedding-3-small"
    # Must match the vector(...) size in migrations/0001_documents_and_chunks.sql.
    embedding_dimensions: int = 512
    retrieval_top_k: int = 4
    # Refunds above this amount need an approver (docs/PLAN.md section 5).
    refund_approval_threshold: str = "50"
    idempotency_ttl_seconds: int = 7 * 86_400

    # --- Orchestration (phase 5) ---
    run_max_tool_calls: int = 8
    run_max_revisions: int = 1
    graph_recursion_limit: int = 40
    approval_ttl_seconds: int = 86_400
    max_question_chars: int = 4_000

    # --- derived ----------------------------------------------------------------------------
    @property
    def environment(self) -> Environment:
        if self.app_env is not None:
            return self.app_env
        if self.vercel_env in ("production", "preview", "development"):
            return self.vercel_env  # type: ignore[return-value]
        return "development"

    @property
    def is_deployed(self) -> bool:
        """True on a Vercel preview or production deployment, whatever APP_ENV says."""
        return self.vercel_env in ("preview", "production") or self.environment in ("preview", "production")

    @property
    def version(self) -> str:
        return __version__

    @property
    def resolved_issuer(self) -> str | None:
        if self.oidc_issuer:
            return self.oidc_issuer.rstrip("/")
        if self.clerk_publishable_key:
            return issuer_from_clerk_publishable_key(self.clerk_publishable_key)
        return None

    @property
    def resolved_kv_backend(self) -> Literal["memory", "upstash"]:
        if self.kv_backend is not None:
            return self.kv_backend
        return "upstash" if self.upstash_rest_url and self.upstash_rest_token else "memory"

    @property
    def resolved_authorized_parties(self) -> list[str]:
        """OIDC_AUTHORIZED_PARTIES if set. Otherwise, on Vercel, this deployment's own origins:
        web and API share one origin, so a Clerk token minted by this app's pages carries one of
        them in `azp`. A token minted for any other origin is still refused. Custom domains are
        not known here: list every origin in OIDC_AUTHORIZED_PARTIES when one is added."""
        if self.oidc_authorized_parties:
            return list(self.oidc_authorized_parties)
        if self.vercel_env is None:
            return []
        hosts = (self.vercel_url, self.vercel_branch_url, self.vercel_project_production_url)
        return sorted(
            {f"https://{h.strip().removeprefix('https://').rstrip('/')}" for h in hosts if h and h.strip()}
        )

    @property
    def resolved_jwks_url(self) -> str | None:
        if self.oidc_jwks_url:
            return self.oidc_jwks_url
        issuer = self.resolved_issuer
        return issuer + "/.well-known/jwks.json" if issuer else None

    @property
    def use_proxy_headers(self) -> bool:
        if self.trust_proxy_headers is not None:
            return self.trust_proxy_headers
        return self.vercel_env is not None

    def rate_limit_for(self, role: str) -> int:
        return int(getattr(self, f"rate_limit_{role}", self.rate_limit_viewer))

    # --- validation -------------------------------------------------------------------------
    @field_validator("oidc_algorithms")
    @classmethod
    def _only_asymmetric_algorithms(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("OIDC_ALGORITHMS must name at least one algorithm")
        for alg in value:
            if alg in FORBIDDEN_JWT_ALGORITHMS or alg.lower() == "none":
                raise ValueError(f"JWT algorithm {alg!r} is never accepted")
            if alg not in ALLOWED_JWT_ALGORITHMS:
                raise ValueError(f"JWT algorithm {alg!r} is not supported")
        return value

    @model_validator(mode="after")
    def _check_auth_configuration(self) -> Settings:
        if self.auth_mode == "dev":
            if self.is_deployed:
                raise ValueError("AUTH_MODE=dev is refused on preview and production deployments")
            return self
        # OIDC mode is the default, so a missing issuer only fails once a token is verified
        # (see security.jwt); here we reject configurations that are wrong rather than absent.
        if self.resolved_issuer and not (self.oidc_audience or self.resolved_authorized_parties):
            raise ValueError("Set OIDC_AUDIENCE or OIDC_AUTHORIZED_PARTIES so tokens are bound to this app")
        jwks = self.resolved_jwks_url
        if jwks and self.is_deployed and not jwks.startswith("https://"):
            raise ValueError("The JWKS URL must use https on deployed environments")
        return self

    @model_validator(mode="after")
    def _check_model_configuration(self) -> Settings:
        if self.model_transport == "fake" and self.is_deployed:
            raise ValueError("MODEL_TRANSPORT=fake is refused on preview and production deployments")
        if not 0 < self.run_deadline_seconds <= self.function_max_duration_seconds - 20:
            raise ValueError(
                "RUN_DEADLINE_SECONDS must be positive and at least 20 s under the function limit"
            )
        return self

    @model_validator(mode="after")
    def _check_kv_configuration(self) -> Settings:
        if self.kv_backend == "upstash" and not (self.upstash_rest_url and self.upstash_rest_token):
            raise ValueError("KV_BACKEND=upstash needs UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN")
        return self

    @model_validator(mode="after")
    def _check_deployment_storage(self) -> Settings:
        """A deployment runs on many short-lived instances. Rate limits, spend counters and the
        idempotency keys that stop an approved refund from running twice need the shared
        key-value store; runs waiting for approval, approvals and the audit log need Postgres.
        In-memory stores there would silently weaken those checks, so they are refused."""
        if not self.is_deployed:
            return self
        if self.resolved_kv_backend != "upstash":
            raise ValueError("Deployments need Upstash: set KV_REST_API_URL and KV_REST_API_TOKEN")
        if self.database_url is None:
            raise ValueError("Deployments need Postgres: set DATABASE_URL")
        return self


def issuer_from_clerk_publishable_key(key: str) -> str | None:
    """`pk_test_<base64("<frontend-api-host>$")>` -> `https://<frontend-api-host>`, else None."""
    import base64
    import binascii

    prefix, _, encoded = key.partition("_")
    environment, _, encoded = encoded.partition("_")
    if prefix != "pk" or environment not in ("test", "live") or not encoded:
        return None
    try:
        decoded = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    host = decoded.removesuffix("$")
    if not host or "/" in host or " " in host or not decoded.endswith("$"):
        return None
    return f"https://{host}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
