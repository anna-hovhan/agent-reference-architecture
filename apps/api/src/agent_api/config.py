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
    kv_backend: Literal["memory", "upstash"] = "memory"
    # Vercel's Upstash integration sets KV_REST_API_URL / KV_REST_API_TOKEN; a direct Upstash
    # database uses UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN. Either pair works.
    upstash_rest_url: str | None = Field(
        default=None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_URL", "KV_REST_API_URL")
    )
    upstash_rest_token: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("UPSTASH_REDIS_REST_TOKEN", "KV_REST_API_TOKEN")
    )
    kv_key_prefix: str = "sopc:"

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
        if self.resolved_issuer and not (self.oidc_audience or self.oidc_authorized_parties):
            raise ValueError("Set OIDC_AUDIENCE or OIDC_AUTHORIZED_PARTIES so tokens are bound to this app")
        jwks = self.resolved_jwks_url
        if jwks and self.is_deployed and not jwks.startswith("https://"):
            raise ValueError("The JWKS URL must use https on deployed environments")
        return self

    @model_validator(mode="after")
    def _check_kv_configuration(self) -> Settings:
        if self.kv_backend == "upstash" and not (self.upstash_rest_url and self.upstash_rest_token):
            raise ValueError("KV_BACKEND=upstash needs UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN")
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
