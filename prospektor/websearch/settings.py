"""The switch of the website stage and its provider chain, from the environment."""

import os

from pydantic_settings import BaseSettings, SettingsConfigDict

from prospektor.websearch.brave import BraveSearch
from prospektor.websearch.provider import SearchProvider
from prospektor.websearch.serper import SERPER_RATE_PER_S_UNVERIFIED, Serper


class WebsiteSearchSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", env_ignore_empty=True, extra="ignore")

    website_search: bool = False  # the switch: off, a search runs as it did before the stage existed
    website_search_max_per_search: int = 100
    website_search_rate_per_s: float = SERPER_RATE_PER_S_UNVERIFIED
    website_search_concurrency: int = 4
    # The operator states that the Brave plan grants storage rights (its terms §3(b)(i)).
    brave_storage_rights: bool = False


def _platform_key(name: str) -> str | None:
    """`PROSPEKTOR_<NAME>` first, the unprefixed name as a fallback."""
    return os.environ.get(f"PROSPEKTOR_{name}") or os.environ.get(name) or None


def providers() -> list[SearchProvider]:
    """The chain, in the order it is asked. Empty when the stage is off or no provider may be used."""
    settings = WebsiteSearchSettings()
    if not settings.website_search:
        return []
    chain: list[SearchProvider] = []
    if key := _platform_key("SERPER_API_KEY"):
        chain.append(Serper(key))
    if (key := _platform_key("BRAVE_API_KEY")) and settings.brave_storage_rights:
        chain.append(BraveSearch(key))
    return chain


def lookups_per_search() -> int:
    """How many leads of one search may be looked up. 0: `resolve` creates no `website` task."""
    return max(0, WebsiteSearchSettings().website_search_max_per_search) if providers() else 0
