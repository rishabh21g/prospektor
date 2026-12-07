"""The finders of a search as a chain: asked in order, cheapest first.

The chain is a tuple of `EmailFinds`. The `enrich` stage asks one link at a time and stops at the
first whose addresses meet the lead's stop condition, so a dearer provider is paid only when a
cheaper one left the lead without an address.
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Any

from prospektor.pipeline.ports import EmailFinds, Finds

PATTERN_GUESS = "pattern_guess"
# The shared inboxes a small business most often has. An ESTIMATE: no run has measured which exist.
GUESSED_LOCALS = ("info", "contact", "hello", "office")


def links(finder: EmailFinds | tuple[EmailFinds, ...] | None) -> tuple[EmailFinds, ...]:
    """The port as a chain: a lone finder is a chain of one."""
    if finder is None:
        return ()
    return finder if isinstance(finder, tuple) else (finder,)


def names(finder: EmailFinds | tuple[EmailFinds, ...] | None) -> frozenset[str]:
    """The sources a chain stores addresses under."""
    return frozenset(link.name for link in links(finder))


def _cost(finder: Any) -> Decimal:
    """What a thousand lookups cost. A finder that declares no price is asked last."""
    price = getattr(getattr(getattr(finder, "spec", None), "cost", None), "usd_per_1000", None)
    return Decimal("Infinity") if price is None else price


def cheapest_first(finders: Iterable[Any]) -> list[Any]:
    """Finders by declared price, then by name so the order never depends on how they were listed."""
    return sorted(finders, key=lambda finder: (_cost(finder), finder.name))


class PatternGuess:
    """The last email step: the usual shared inboxes of a domain, as guesses.

    A guess is not a known address. The stage attaches one only when the verifier answers `ok` for
    it, so this does nothing where no verifier runs, and nothing for a domain that accepts every address.
    """

    name = PATTERN_GUESS
    guessed = True

    def __init__(self, *, today=date.today):
        self._today = today

    async def find(self, domain: str) -> Finds:
        return Finds(emails=[f"{local}@{domain}" for local in GUESSED_LOCALS], checked=self._today())
