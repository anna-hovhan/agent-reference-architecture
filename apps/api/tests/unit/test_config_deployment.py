"""Deployment settings: Clerk tokens bound to this deployment's origins, shared stores required."""

from __future__ import annotations

import pytest

from agent_api.config import Settings

STORES = {
    "DATABASE_URL": "postgresql://db.example.com/x",
    "UPSTASH_REDIS_REST_URL": "https://kv.example.com",
    "UPSTASH_REDIS_REST_TOKEN": "t",
}
PK = "pk_test_ZXhhbXBsZS5jbGVyay5hY2NvdW50cy5kZXYk"  # encodes example.clerk.accounts.dev


def test_explicit_parties_win() -> None:
    s = Settings(
        clerk_publishable_key=PK,
        oidc_authorized_parties=["https://app.example.com"],
        vercel_env="preview",
        vercel_url="x.vercel.app",
        **STORES,
    )
    assert s.resolved_authorized_parties == ["https://app.example.com"]


def test_on_vercel_the_deployment_origins_are_used() -> None:
    s = Settings(
        clerk_publishable_key=PK,
        vercel_env="preview",
        vercel_url="proj-abc123.vercel.app",
        vercel_branch_url="proj-git-main.vercel.app",
        vercel_project_production_url="proj.vercel.app",
        **STORES,
    )
    assert s.resolved_authorized_parties == [
        "https://proj-abc123.vercel.app",
        "https://proj-git-main.vercel.app",
        "https://proj.vercel.app",
    ]


def test_off_vercel_nothing_is_derived_and_an_issuer_without_binding_is_refused() -> None:
    assert Settings(app_env="development").resolved_authorized_parties == []
    with pytest.raises(ValueError, match="OIDC_AUDIENCE or OIDC_AUTHORIZED_PARTIES"):
        Settings(clerk_publishable_key=PK, app_env="development")


DEPLOYED = {
    "vercel_env": "preview",
    "oidc_issuer": "https://issuer.example.com",
    "oidc_audience": "app",
}


def test_upstash_is_chosen_when_its_credentials_are_present() -> None:
    s = Settings(
        app_env="development", UPSTASH_REDIS_REST_URL="https://kv.example.com", UPSTASH_REDIS_REST_TOKEN="t"
    )
    assert s.resolved_kv_backend == "upstash"
    assert Settings(app_env="development").resolved_kv_backend == "memory"


def test_deployments_refuse_in_memory_stores() -> None:
    with pytest.raises(ValueError, match="Deployments need Upstash"):
        Settings(**DEPLOYED, DATABASE_URL="postgresql://db.example.com/x")
    with pytest.raises(ValueError, match="Deployments need Upstash"):
        Settings(
            **DEPLOYED,
            DATABASE_URL="postgresql://db.example.com/x",
            kv_backend="memory",
            UPSTASH_REDIS_REST_URL="https://kv.example.com",
            UPSTASH_REDIS_REST_TOKEN="t",
        )
    with pytest.raises(ValueError, match="Deployments need Postgres"):
        Settings(**DEPLOYED, UPSTASH_REDIS_REST_URL="https://kv.example.com", UPSTASH_REDIS_REST_TOKEN="t")
    ok = Settings(
        **DEPLOYED,
        DATABASE_URL="postgresql://db.example.com/x",
        UPSTASH_REDIS_REST_URL="https://kv.example.com",
        UPSTASH_REDIS_REST_TOKEN="t",
    )
    assert ok.resolved_kv_backend == "upstash"
