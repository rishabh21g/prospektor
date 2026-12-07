"""Which finders a chain holds, from the environment.

PROSPEKTOR_EMAIL_FINDERS is `auto` (the default: every finder whose key is set, cheapest first by its
declared price) or a comma list that picks the finders and their order. `pattern_guess` is never in
`auto`, and is always last when named. On the platform a finder on the kill switch is left out.
"""

import logging
from typing import Any

from prospektor.core.keys import provider_key, requested
from prospektor.pipeline.chain import PATTERN_GUESS, PatternGuess, cheapest_first
from prospektor.sources.live.anymailfinder import AnymailFinder
from prospektor.sources.live.findymail import FindymailFinder
from prospektor.sources.live.hunter import HunterFinder
from prospektor.sources.live.icypeas import IcypeasFinder
from prospektor.sources.live.prospeo import ProspeoFinder
from prospektor.sources.registry import disabled_sources

logger = logging.getLogger(__name__)

FINDERS_ENV = "PROSPEKTOR_EMAIL_FINDERS"
PROVIDERS = (IcypeasFinder, HunterFinder, AnymailFinder, FindymailFinder, ProspeoFinder)


def _keyed(names: list[str] | None, switched_off: frozenset[str]) -> list[Any]:
    """The providers asked for that have a key, in the order asked (`auto`: cheapest first)."""
    by_name = {provider.name: provider for provider in PROVIDERS}
    if names is not None:
        unknown = [name for name in names if name not in by_name and name != PATTERN_GUESS]
        if unknown:
            logger.warning("%s names no finder called %s", FINDERS_ENV, ", ".join(unknown))
    chosen = PROVIDERS if names is None else [by_name[name] for name in names if name in by_name]
    built = [
        provider(key)
        for provider in chosen
        if provider.name not in switched_off and (key := provider_key(provider.spec.credential.env_var))
    ]
    return cheapest_first(built) if names is None else built


def build_finders(*, platform: bool = True) -> tuple[Any, ...] | None:
    """The chain, None when nothing is in it. `platform=False` (the CLI, the MCP server) ignores the
    kill switch: there the key is the user's own."""
    names = requested(FINDERS_ENV)
    switched_off = disabled_sources() if platform else frozenset()
    chain = _keyed(names, switched_off)
    if names is not None and PATTERN_GUESS in names and PATTERN_GUESS not in switched_off:
        chain.append(PatternGuess())
    if not chain:
        if platform:
            logger.warning("no email finder is configured: finding is skipped")
        return None
    logger.info("email finders, in the order they are asked: %s", ", ".join(finder.name for finder in chain))
    return tuple(chain)

