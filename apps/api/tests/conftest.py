from __future__ import annotations

from collections.abc import Iterator

import pytest

from agent_api.config import get_settings


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test reads settings fresh from its own environment."""
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
