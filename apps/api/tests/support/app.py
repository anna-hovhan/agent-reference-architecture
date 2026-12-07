from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from agent_api.app import create_app
from agent_api.services import build_services
from tests.support.auth import FakeIdentityProvider, oidc_settings


def make_app(idp: FakeIdentityProvider, **settings_overrides: Any) -> FastAPI:
    settings = oidc_settings(**settings_overrides)
    verifier, _ = idp.verifier()
    return create_app(settings, build_services(settings, verifier=verifier))


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
