"""Bearer token verification for any OIDC issuer (Clerk by default), plus local dev tokens.

What is checked, in order:
1. The header names an algorithm on the allow-list. `none` and HMAC are never on it.
2. The signing key is found by `kid` in the issuer's JWKS (cached; an unknown `kid` triggers at
   most one refetch per `min_refresh_seconds`, so junk tokens cannot hammer the issuer).
3. The signature, `exp`, `nbf`, `iat` and `iss` are verified by PyJWT, with a small leeway.
4. The token is bound to this app: `aud` when an audience is configured, `azp` when authorized
   parties are configured (Clerk session tokens use `azp`).
5. `sub` is present, and the role claim maps to a known role. A missing or unknown role is a 403.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec

from agent_api.config import FORBIDDEN_JWT_ALGORITHMS
from agent_api.security.principal import Principal
from agent_api.security.rbac import parse_role

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """Authentication failed. `reason` is a short code for logs; clients get a generic message."""

    def __init__(self, reason: str, *, status_code: int = 401) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class VerificationKey:
    jwk: jwt.PyJWK
    declared_alg: str | None


def _to_key(raw: dict[str, Any]) -> VerificationKey:
    alg = raw.get("alg")
    return VerificationKey(jwk=jwt.PyJWK(raw), declared_alg=alg if isinstance(alg, str) else None)


class KeySource(Protocol):
    async def get_key(self, kid: str | None) -> VerificationKey: ...


class StaticKeySource:
    """A fixed set of keys, used for dev tokens and tests."""

    def __init__(self, jwks: dict[str, Any]) -> None:
        self._keys = {key.get("kid"): _to_key(key) for key in jwks.get("keys", [])}

    async def get_key(self, kid: str | None) -> VerificationKey:
        key = self._keys.get(kid)
        if key is None:
            raise AuthError("unknown_kid")
        return key


class RemoteJWKS:
    """Fetches and caches an issuer's JWKS over HTTPS."""

    def __init__(
        self,
        url: str,
        *,
        cache_seconds: int = 600,
        min_refresh_seconds: int = 30,
        timeout_seconds: float = 5.0,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._cache_seconds = cache_seconds
        self._min_refresh_seconds = min_refresh_seconds
        self._client = httpx.AsyncClient(timeout=timeout_seconds, transport=transport, follow_redirects=False)
        self._clock = clock
        self._keys: dict[str | None, VerificationKey] = {}
        self._fetched_at: float | None = None
        self._lock = asyncio.Lock()
        self.fetch_count = 0

    async def _refresh(self) -> None:
        self.fetch_count += 1
        try:
            response = await self._client.get(self._url, headers={"Accept": "application/json"})
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("jwks_fetch_failed", extra={"error": type(exc).__name__})
            raise AuthError("jwks_unavailable", status_code=503) from exc
        keys: dict[str | None, VerificationKey] = {}
        for raw in body.get("keys", []) if isinstance(body, dict) else []:
            if raw.get("use", "sig") != "sig":
                continue
            try:
                keys[raw.get("kid")] = _to_key(raw)
            except jwt.PyJWTError:
                continue  # skip key types this verifier cannot use
        self._keys = keys
        self._fetched_at = self._clock()

    async def get_key(self, kid: str | None) -> VerificationKey:
        async with self._lock:
            now = self._clock()
            stale = self._fetched_at is None or now - self._fetched_at >= self._cache_seconds
            if stale:
                await self._refresh()
            elif kid not in self._keys and now - (self._fetched_at or 0) >= self._min_refresh_seconds:
                # Key rotation: the issuer may have published a new key since the last fetch.
                await self._refresh()
            key = self._keys.get(kid)
        if key is None:
            raise AuthError("unknown_kid")
        return key

    async def aclose(self) -> None:
        await self._client.aclose()


def _claim(claims: dict[str, Any], path: str) -> Any:
    value: Any = claims
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


class TokenVerifier:
    def __init__(
        self,
        *,
        key_source: KeySource,
        issuer: str,
        algorithms: Sequence[str],
        audience: str | None = None,
        authorized_parties: Sequence[str] = (),
        role_claim: str = "role",
        leeway_seconds: int = 30,
    ) -> None:
        if not audience and not authorized_parties:
            raise ValueError("A token verifier needs an audience or authorized parties")
        bad = [a for a in algorithms if a in FORBIDDEN_JWT_ALGORITHMS or a.lower() == "none"]
        if bad or not algorithms:
            raise ValueError(f"Refusing algorithm allow-list {list(algorithms)}")
        self._keys = key_source
        self._issuer = issuer
        self._algorithms = list(algorithms)
        self._audience = audience
        self._authorized_parties = frozenset(authorized_parties)
        self._role_claim = role_claim
        self._leeway = leeway_seconds

    async def verify(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthError("malformed") from exc
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self._algorithms:
            raise AuthError("algorithm_not_allowed")
        key = await self._keys.get_key(header.get("kid"))
        if key.declared_alg is not None and key.declared_alg != alg:
            raise AuthError("algorithm_key_mismatch")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=key.jwk,
                algorithms=[alg],
                issuer=self._issuer,
                audience=self._audience,
                leeway=self._leeway,
                options={
                    "require": ["exp", "iat", "iss", "sub"],
                    "verify_aud": self._audience is not None,
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("expired") from exc
        except jwt.ImmatureSignatureError as exc:
            raise AuthError("not_yet_valid") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError("wrong_issuer") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError("wrong_audience") from exc
        except jwt.InvalidSignatureError as exc:
            raise AuthError("bad_signature") from exc
        except jwt.PyJWTError as exc:
            raise AuthError("invalid_token") from exc

        if self._authorized_parties and claims.get("azp") not in self._authorized_parties:
            raise AuthError("wrong_authorized_party")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject or len(subject) > 200:
            raise AuthError("bad_subject")
        role = parse_role(_claim(claims, self._role_claim))
        if role is None:
            raise AuthError("no_role", status_code=403)
        session = claims.get("sid")
        return Principal(
            user_id=subject,
            role=role,
            issuer=self._issuer,
            session_id=session if isinstance(session, str) else None,
        )


class DevTokenIssuer:
    """Signs short-lived ES256 tokens with a key pair that exists only in this process.

    Used when AUTH_MODE=dev. Settings refuse dev mode on preview and production deployments, so
    no deployed environment can mint tokens this way.
    """

    issuer = "urn:agent-api:dev"
    audience = "agent-api-dev"
    algorithm = "ES256"

    def __init__(self, ttl_seconds: int = 3600) -> None:
        self._private_key = ec.generate_private_key(ec.SECP256R1())
        self._kid = "dev-" + secrets.token_hex(4)
        self._ttl = ttl_seconds

    def jwks(self) -> dict[str, Any]:
        public = jwt.algorithms.ECAlgorithm.to_jwk(self._private_key.public_key(), as_dict=True)
        return {"keys": [{**public, "kid": self._kid, "alg": self.algorithm, "use": "sig"}]}

    def verifier(self) -> TokenVerifier:
        return TokenVerifier(
            key_source=StaticKeySource(self.jwks()),
            issuer=self.issuer,
            audience=self.audience,
            algorithms=[self.algorithm],
        )

    def issue(self, user_id: str, role: str) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "aud": self.audience,
            "sub": user_id,
            "role": role,
            "iat": now,
            "nbf": now,
            "exp": now + self._ttl,
        }
        return jwt.encode(claims, self._private_key, algorithm=self.algorithm, headers={"kid": self._kid})
