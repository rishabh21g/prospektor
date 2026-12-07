"""Hunter's Domain Search as a `find_email` connector: the addresses Hunter knows for a domain.

Built from Hunter's public pages, read 2026-10-08, and never run against Hunter (`verified=False`):
https://hunter.io/api-documentation/v2 (endpoint, fields, key header, limits, status codes),
https://help.hunter.io/en/articles/12149400-hunter-api-for-data-plans (credits, what may be built),
https://hunter.io/terms-of-service (dated 2024-05-23). What those pages left open is a constant
named `UNVERIFIED_*` below. Ships switched off.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from prospektor.pipeline.finding import confident
from prospektor.sources.base import CallContext
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.live.calls import json_call
from prospektor.sources.record import ContactValue
from prospektor.sources.spec import (
    Capability,
    CostModel,
    CredentialSpec,
    Licence,
    Provides,
    RateLimit,
    SourceSpec,
)  # fmt: skip

NAME = "hunter"
KEY_ENV = "PROSPEKTOR_HUNTER_API_KEY"
URL = "https://api.hunter.io/v2/domain-search"
KEY_HEADER = "X-API-KEY"  # the key never travels in the URL, so it is in no log line
# Role addresses only: most of these businesses have no named person, and a shared cache of named
# people's addresses is what the compliance position avoids.
ADDRESS_TYPE = "generic"
# "1 Search credit for 1 to 10 email addresses per domain returned": ten keeps a call at one credit.
LIMIT = 10
# The documented limit is 15 requests a second and 500 a minute (8.3 a second); this is a TARGET under it.
REQUESTS_PER_SECOND = 5.0

# The help page says one credit per call of up to ten addresses; the pricing page says "1 credit =
# 1 email found via Domain Search". Not settled: a call may cost up to LIMIT credits.
UNVERIFIED_CREDITS_PER_CALL = 1
# The Starter plan, $49 for 2,000 credits, at one credit a call. API-only plans are priced on request.
UNVERIFIED_USD_PER_1000 = Decimal("24.5")
# The reference lists 403 as "rate limit reached" and 429 as "usage limit exceeded". Read once, from
# a summary of the page: the two may be the other way round.
UNVERIFIED_RATE_LIMITED = 403
UNVERIFIED_QUOTA_USED_UP = 429

SPEC = SourceSpec(
    name=NAME,
    kind="live",
    capabilities=frozenset({Capability.FIND_EMAIL}),
    provides=frozenset({Provides.EMAIL}),
    credential=CredentialSpec(scope="platform", env_var=KEY_ENV),
    cost=CostModel(
        unit="lookup", usd_per_1000=UNVERIFIED_USD_PER_1000, billed_to="platform",
        source_url="https://hunter.io/pricing",
    ),  # fmt: skip
    rate_limit=RateLimit(requests_per_second=REQUESTS_PER_SECOND, concurrency=5, bucket="platform"),
    timeout_s=15.0,  # ESTIMATE
    licence=Licence(name="Hunter Terms of Service", url="https://hunter.io/terms-of-service", resale="unconfirmed"),
    data_scope="shared",
    default_enabled=False,
    verified=False,
)


def _reason(body: dict[str, Any]) -> str:
    """Hunter's own error id, which names the fault and carries nothing of the request."""
    errors = body.get("errors")
    first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
    return str(first.get("id") or "no reason given")[:80]


def addresses(body: dict[str, Any], fetched: datetime) -> list[ContactValue]:
    """The role addresses of a Domain Search answer that Hunter is confident enough of."""
    data = body.get("data")
    listed = data.get("emails") if isinstance(data, dict) else None
    found = []
    for entry in listed if isinstance(listed, list) else []:
        if not isinstance(entry, dict) or entry.get("type") != ADDRESS_TYPE:
            continue
        value, confidence = entry.get("value"), entry.get("confidence")
        if isinstance(value, str) and isinstance(confidence, int | float) and confident(confidence / 100):
            found.append(ContactValue(value=value.lower(), source=NAME, fetched_at=fetched.date(), kind=ADDRESS_TYPE))
    return found


class HunterFinder:
    """`EmailFinder` on the platform's Hunter key. It asks for no named person."""

    name = NAME
    spec = SPEC
    returns_role_addresses = True

    def __init__(self, api_key: str, *, now=lambda: datetime.now(UTC)):
        self._key = api_key
        self._now = now

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]:
        status, body = await json_call(
            ctx.http, "GET", URL, vendor="Hunter", timeout_s=SPEC.timeout_s,
            params={"domain": domain, "type": ADDRESS_TYPE, "limit": LIMIT}, headers={KEY_HEADER: self._key},
        )  # fmt: skip
        if status == 200:
            return addresses(body, self._now())
        if status in (401, UNVERIFIED_QUOTA_USED_UP):
            raise SourceRejected(f"Hunter refused the key ({status}: {_reason(body)})")
        if status == UNVERIFIED_RATE_LIMITED or status >= 500:
            raise SourceError(f"Hunter is busy ({status})", retry=True)
        raise SourceError(f"Hunter refused the request ({status}: {_reason(body)})", retry=False)
