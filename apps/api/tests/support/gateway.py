from __future__ import annotations

from typing import Any

from agent_api.config import Settings
from agent_api.gateway.budget import DailySpend, RunLimits, RunMeter
from agent_api.gateway.fake import FakeModel
from agent_api.gateway.gateway import CredentialProvider, ModelGateway, build_gateway
from agent_api.gateway.pricing import usd_to_micro
from agent_api.storage.kv import InMemoryKeyValueStore, KeyValueStore


def make_gateway(
    fake: FakeModel,
    *,
    kv: KeyValueStore | None = None,
    credential: CredentialProvider | None = None,
    **settings: Any,
) -> ModelGateway:
    values: dict[str, Any] = {"app_env": "test", "model_transport": "fake", "model_max_retries": 0}
    values.update(settings)
    daily = DailySpend(kv or InMemoryKeyValueStore())
    return build_gateway(Settings(**values), daily, http_client=fake.http_client(), credential=credential)


def make_meter(
    *,
    user_id: str = "user_agent_1",
    max_tokens: int = 1_000_000,
    max_usd: str = "5",
    daily_usd: str = "50",
    deadline_seconds: float = 120,
) -> RunMeter:
    return RunMeter(
        run_id="run_test",
        user_id=user_id,
        limits=RunLimits(
            max_tokens=max_tokens,
            max_micro_usd=usd_to_micro(max_usd),
            user_daily_max_micro_usd=usd_to_micro(daily_usd),
        ),
        deadline_seconds=deadline_seconds,
    )


USER = [{"role": "user", "content": "How long do refunds take?"}]
