"""Test identity provider: an RSA key pair, a JWKS served over a mock HTTP transport, and a
token factory that can produce valid and deliberately broken tokens."""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_api.config import Settings
from agent_api.security.jwt import RemoteJWKS, TokenVerifier

ISSUER = "https://idp.example.test"
AUDIENCE = "support-ops-copilot"
JWKS_URL = ISSUER + "/.well-known/jwks.json"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class FakeIdentityProvider:
    def __init__(self, kid: str = "key-1") -> None:
        self.keys: dict[str, rsa.RSAPrivateKey] = {}
        self.current_kid = kid
        self.add_key(kid)
        self.jwks_requests = 0
        self.jwks_status = 200

    def add_key(self, kid: str) -> None:
        self.keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def rotate(self, kid: str) -> None:
        self.add_key(kid)
        self.current_kid = kid

    def jwks(self) -> dict[str, Any]:
        keys = []
        for kid, private in self.keys.items():
            public = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
            keys.append({**public, "kid": kid, "alg": "RS256", "use": "sig"})
        return {"keys": keys}

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == JWKS_URL
            self.jwks_requests += 1
            if self.jwks_status != 200:
                return httpx.Response(self.jwks_status)
            return httpx.Response(200, json=self.jwks())

        return httpx.MockTransport(handler)

    def claims(self, **overrides: Any) -> dict[str, Any]:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "user_agent_1",
            "role": "agent",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
        }
        claims.update(overrides)
        return {k: v for k, v in claims.items() if v is not None}

    def token(self, *, kid: str | None = None, headers: dict[str, Any] | None = None, **claims: Any) -> str:
        kid = kid or self.current_kid
        return jwt.encode(
            self.claims(**claims), self.keys[kid], algorithm="RS256", headers={"kid": kid, **(headers or {})}
        )

    def unsigned_token(self, **claims: Any) -> str:
        header = _b64(json.dumps({"alg": "none", "typ": "JWT", "kid": self.current_kid}).encode())
        payload = _b64(json.dumps(self.claims(**claims)).encode())
        return f"{header}.{payload}."

    def hs256_with_public_key(self, **claims: Any) -> str:
        """The algorithm-confusion attack: HMAC "signed" with the issuer's public key."""
        public_pem = (
            self.keys[self.current_kid]
            .public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        )
        header = _b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": self.current_kid}).encode())
        payload = _b64(json.dumps(self.claims(**claims)).encode())
        import hashlib
        import hmac

        signature = hmac.new(public_pem, f"{header}.{payload}".encode(), hashlib.sha256).digest()
        return f"{header}.{payload}.{_b64(signature)}"

    def verifier(self, **overrides: Any) -> tuple[TokenVerifier, RemoteJWKS]:
        jwks = RemoteJWKS(
            JWKS_URL, transport=self.transport(), min_refresh_seconds=overrides.pop("min_refresh", 30)
        )
        options: dict[str, Any] = {
            "key_source": jwks,
            "issuer": ISSUER,
            "audience": AUDIENCE,
            "algorithms": ["RS256"],
        }
        options.update(overrides)
        return TokenVerifier(**options), jwks


def oidc_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "auth_mode": "oidc",
        "oidc_issuer": ISSUER,
        "oidc_audience": AUDIENCE,
    }
    values.update(overrides)
    return Settings(**values)


def tamper_payload(token: str, **changes: Any) -> str:
    header, payload, signature = token.split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data.update(changes)
    return f"{header}.{_b64(json.dumps(data).encode())}.{signature}"
