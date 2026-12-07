"""Several verifiers as one: the next is asked only when the one before could not decide.

PROSPEKTOR_EMAIL_VERIFIERS is `auto` (every verifier with a key, cheapest first) or a comma list that
picks them and their order. A verifier that refuses its key is left out for the rest of the chain's life.
"""

import logging
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from prospektor.core.keys import provider_key, requested
from prospektor.verify.millionverifier import MillionVerifier
from prospektor.verify.neverbounce import NeverBounce
from prospektor.verify.provider import MissingVerifierKey, Verifier, VerifierError, VerifierRejected
from prospektor.verify.zerobounce import ZeroBounce

logger = logging.getLogger(__name__)

VERIFIERS_ENV = "PROSPEKTOR_EMAIL_VERIFIERS"
PROVIDERS = (MillionVerifier, ZeroBounce, NeverBounce)
# Answers that leave the question open: the next verifier is asked. Of two open answers, the first kept wins.
INCONCLUSIVE = ("catch_all", "unknown")


class Verdict(BaseModel, frozen=True):
    status: str
    verifier: str  # the verifier whose answer this is


async def verdict_of(verifier: Any, email: str) -> Verdict:
    """A chain's verdict, or a lone verifier's answer under its own name."""
    if isinstance(verifier, VerifierChain):
        return await verifier.decide(email)
    return Verdict(status=await verifier.verify(email), verifier=verifier.name)


class VerifierChain:
    """A `Verifier` over several. `refused` holds each one that refused its key, with the reason."""

    def __init__(self, links: list[Verifier]):
        if not links:
            raise ValueError("a verifier chain needs at least one verifier")
        self.links = tuple(links)
        self.name = links[0].name
        self.refused: dict[str, str] = {}

    @property
    def busy(self) -> Any:
        """The first rate-limit hold a gated link met (`workers.providers.GatedVerifier`)."""
        return next((link.busy for link in self.links if getattr(link, "busy", None)), None)

    async def decide(self, email: str) -> Verdict:
        kept: Verdict | None = None
        failure: VerifierError | None = None
        for link in self.links:
            if link.name in self.refused:
                continue
            try:
                status = await link.verify(email)
            except VerifierRejected as refused:
                self.refused.setdefault(link.name, str(refused))
                continue
            except VerifierError as error:
                failure = error
                continue
            if status not in INCONCLUSIVE:
                return Verdict(status=status, verifier=link.name)
            if kept is None or INCONCLUSIVE.index(status) < INCONCLUSIVE.index(kept.status):
                kept = Verdict(status=status, verifier=link.name)
        if kept is not None:
            return kept
        if len(self.refused) == len(self.links):
            raise VerifierRejected(next(iter(self.refused.values())))
        raise failure or VerifierError("no verifier could check this address", retry=False)

    async def verify(self, email: str) -> str:
        return (await self.decide(email)).status

    async def aclose(self) -> None:
        for link in self.links:
            await link.aclose()


def _price(provider: Any) -> Decimal:
    return provider.usd_per_1000 if provider.usd_per_1000 is not None else Decimal("Infinity")


def configured() -> list[tuple[Any, str]]:
    """(class, key) of each verifier the environment asks for and has a key for, in the order asked."""
    by_name = {provider.name: provider for provider in PROVIDERS}
    names = requested(VERIFIERS_ENV)
    if names is None:
        chosen = sorted(PROVIDERS, key=lambda provider: (_price(provider), provider.name))
    else:
        unknown = [name for name in names if name not in by_name]
        if unknown:
            logger.warning("%s names no verifier called %s", VERIFIERS_ENV, ", ".join(unknown))
        chosen = [by_name[name] for name in names if name in by_name]
    return [(provider, key) for provider in chosen if (key := provider_key(provider.key_env))]


def build_verifier() -> Verifier | None:
    """The configured verifier: one alone, a chain of several, None when no key is set."""
    links = [provider(key) for provider, key in configured()]
    if not links:
        return None
    logger.info("email verifiers, in the order they are asked: %s", ", ".join(link.name for link in links))
    return links[0] if len(links) == 1 else VerifierChain(links)


def make_verifier() -> Verifier:
    """The CLI's and the MCP server's verifier. Raises MissingVerifierKey when no key is set."""
    verifier = build_verifier()
    if verifier is None:
        names = ", ".join(provider.key_env.removeprefix("PROSPEKTOR_") for provider in PROVIDERS)
        raise MissingVerifierKey(f"Email verification needs a verifier API key. Set one of {names} and run again.")
    return verifier
