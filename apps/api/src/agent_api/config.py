"""Settings read from the environment.

Every setting has an env var of the same name in upper case (for example `APP_ENV`).
Secrets are typed as `SecretStr` so they never appear in a repr or a log line.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from agent_api import __version__

Environment = Literal["development", "test", "preview", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    # --- deployment -------------------------------------------------------------------------
    # Vercel sets VERCEL_ENV to "production", "preview" or "development". APP_ENV wins locally.
    vercel_env: str | None = None
    app_env: Environment | None = None
    service_name: str = "agent-api"

    @property
    def environment(self) -> Environment:
        if self.app_env is not None:
            return self.app_env
        if self.vercel_env in ("production", "preview", "development"):
            return self.vercel_env  # type: ignore[return-value]
        return "development"

    @property
    def version(self) -> str:
        return __version__


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
