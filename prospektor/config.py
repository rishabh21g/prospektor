"""Settings shared by the v2 services, read from `PROSPEKTOR_*` environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    # One URL per service: each connects as its own database role.
    database_url: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
