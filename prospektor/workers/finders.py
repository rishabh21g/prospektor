"""The worker's finder chain, built once per process from the environment (`sources/finders.py`)."""

from functools import lru_cache
from typing import Any

from prospektor.sources.finders import FINDERS_ENV, PROVIDERS, build_finders

__all__ = ["FINDERS_ENV", "PROVIDERS", "build_finders", "platform_finders"]


@lru_cache
def platform_finders() -> tuple[Any, ...] | None:
    """The process's chain, built once: `Runtime.finder` of a real worker."""
    return build_finders()
