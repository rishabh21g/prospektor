import asyncio
from collections.abc import Callable

from pydantic import BaseModel

from prospektor.core.models import Lead
from prospektor.verify.cache import VerifyCache
from prospektor.verify.chain import Verdict, verdict_of
from prospektor.verify.provider import ACCEPTED, Verifier, VerifierError, VerifierRejected

# Well under any verifier's documented rate, whatever its response time.
CONCURRENT_LOOKUPS = 10
_RETRY_DELAY = 1.0


class VerifyStats(BaseModel):
    looked_up: int = 0  # answered by the verifier in this run
    cached: int = 0
    failed: int = 0  # no answer; marked unknown


async def _lookup(email: str, verifier: Verifier, rejected: list[str], retry_delay: float) -> Verdict | None:
    try:
        return await verdict_of(verifier, email)
    except VerifierRejected:
        raise
    except VerifierError as error:
        if not error.retry:
            raise
    await asyncio.sleep(retry_delay)
    # Another lookup may have been refused during the wait.
    return None if rejected else await verdict_of(verifier, email)


async def ask_verdict(
    address: str, verifier: Verifier, rejected: list[str], retry_delay: float = _RETRY_DELAY
) -> Verdict | None:
    """The verifier's answer and which verifier gave it, or None when it gave none.

    A refusal of the account is recorded in rejected, and nothing is asked once one is there.
    """
    if rejected:
        return None
    try:
        return await _lookup(address, verifier, rejected, retry_delay)
    except VerifierRejected as error:
        # Lookups already in flight are refused too; the first reason is the one kept.
        if not rejected:
            rejected.append(str(error))
    except Exception:
        pass
    return None


async def ask(address: str, verifier: Verifier, rejected: list[str], retry_delay: float = _RETRY_DELAY) -> str | None:
    """The verifier's answer, or None when it gave none."""
    verdict = await ask_verdict(address, verifier, rejected, retry_delay)
    return verdict.status if verdict else None


async def verify_leads(
    leads: list[Lead],
    verifier: Verifier,
    cache: VerifyCache,
    on_status: Callable[[str], None] = lambda message: None,
    retry_delay: float = _RETRY_DELAY,
) -> tuple[list[Lead], VerifyStats]:
    """Record the verifier's answer on every email. A lookup that fails marks the address unknown."""
    addresses = list(dict.fromkeys(email.value for lead in leads for email in lead.emails))
    statuses = {address: cached for address in addresses if (cached := cache.get(address))}
    todo = [address for address in addresses if address not in statuses]
    stats = VerifyStats(cached=len(statuses))
    if todo:
        on_status(f"Verifying {len(todo)} email addresses ({stats.cached} already verified)...")

    limit = asyncio.Semaphore(CONCURRENT_LOOKUPS)
    rejected: list[str] = []

    async def one(address: str) -> None:
        async with limit:
            status = await ask(address, verifier, rejected, retry_delay)
            if status is None:
                statuses[address] = "unknown"
                stats.failed += 1
                return
            statuses[address] = status
            stats.looked_up += 1
            # "unknown" may resolve later, so it is asked again on the next run.
            if status != "unknown":
                cache.put(address, verifier.name, status)

    await asyncio.gather(*(one(address) for address in todo))
    if rejected:
        on_status(f"The verifier refused the request ({rejected[0]}); unverified addresses are marked unknown")
    on_status(
        f"Verified {stats.looked_up} addresses, {stats.cached} more from cache"
        + (f"; {stats.failed} lookups failed and are marked unknown" if stats.failed else "")
    )
    verified = [
        lead.model_copy(
            update={"emails": [e.model_copy(update={"verification": statuses[e.value]}) for e in lead.emails]}
        )
        for lead in leads
    ]
    return verified, stats


def only_accepted(leads: list[Lead]) -> list[Lead]:
    """Drop every address the verifier did not accept. Leads stay, with fewer or no emails."""
    return [
        lead.model_copy(update={"emails": [e for e in lead.emails if e.verification == ACCEPTED]}) for lead in leads
    ]
