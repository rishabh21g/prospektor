"""Icypeas' Domain Scan as a `find_email` connector: the role addresses Icypeas knows for a domain.

Built from Icypeas' public pages, read 2026-10-08, and never run against Icypeas (`verified=False`):
https://api-doc.icypeas.com/getting-started/ (key header, start and read requests),
https://api-doc.icypeas.com/find-emails/domain-scan/ ("all role-based email addresses"),
.../how-works/rate_limits/, .../how-works/credit-cost/, .../how-works/search_statuses/,
.../how-works/certainties/, .../push-notifs/each-item-update/ (the shape of an item).
What those pages left open is a constant named `UNVERIFIED_*` below.

A scan is started and then read: Icypeas answers with an id at once and the addresses later.
"""

import asyncio
from collections.abc import Awaitable, Callable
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

NAME = "icypeas"
KEY_ENV = "PROSPEKTOR_ICYPEAS_API_KEY"
START_URL = "https://app.icypeas.com/api/domain-search"
READ_URL = "https://app.icypeas.com/api/bulk-single-searchs/read"
KEY_HEADER = "Authorization"  # "your API key (and ONLY your API key)": no scheme word before it

PENDING = frozenset({"NONE", "SCHEDULED", "IN_PROGRESS"})
FOUND = frozenset({"FOUND", "DEBITED"})
# A domain Icypeas has nothing for, or cannot read as one: an answer, and cached as a miss.
NOTHING = frozenset({"NOT_FOUND", "DEBITED_NOT_FOUND", "BAD_INPUT"})
OUT_OF_CREDITS = "INSUFFICIENT_FUNDS"
# "99% confidence level" and "95% confidence level"; any other certainty is not an address to keep.
CONFIDENCE = {"ultra_sure": 0.99, "very_sure": 0.99, "probable": 0.95}

# Starting a scan is limited to 10 calls a second, but reading results to 30 calls a minute, and
# every find reads at least once. The gate lets a find start only as often as its reads allow.
READS_PER_MINUTE = 30
# "1 credit if we found emails for this domain", at the dearest plan ($19 for 1,000 credits).
USD_PER_1000 = Decimal("19")

# How long a scan takes is not documented. These waits are an ESTIMATE; a scan still pending after
# them is given up for this lead and asked again by a later search.
UNVERIFIED_POLL_DELAYS_S = (2.0, 4.0, 8.0)
# The read endpoint's answer is documented only as "search items"; `items` is the key other
# integrations use. The item's own shape is the documented one.
UNVERIFIED_ITEMS_KEY = "items"
# Whether a second scan of a domain already found is debited again is not stated.
UNVERIFIED_REPEAT_IS_FREE = False

SPEC = SourceSpec(
    name=NAME,
    kind="live",
    capabilities=frozenset({Capability.FIND_EMAIL}),
    provides=frozenset({Provides.EMAIL}),
    credential=CredentialSpec(scope="platform", env_var=KEY_ENV),
    cost=CostModel(
        unit="lookup", usd_per_1000=USD_PER_1000, billed_to="platform",
        source_url="https://api-doc.icypeas.com/how-works/credit-cost/",
    ),  # fmt: skip
    rate_limit=RateLimit(
        requests_per_second=READS_PER_MINUTE / 60 / len(UNVERIFIED_POLL_DELAYS_S), concurrency=3, bucket="platform"
    ),
    timeout_s=15.0,  # ESTIMATE
    licence=Licence(name="Icypeas Terms of Service", url="https://www.icypeas.com/legal/terms-of-service"),
    data_scope="shared",
    default_enabled=True,
    verified=False,
)


def _refuse(status: int) -> None:
    if status == 401:
        raise SourceRejected("Icypeas refused the key (401)")
    if status == 429 or status >= 500:
        raise SourceError(f"Icypeas is busy ({status})", retry=True)
    if status != 200:
        raise SourceError(f"Icypeas refused the request ({status})", retry=False)


def _item(body: dict[str, Any], key: str) -> dict[str, Any]:
    """The search item of an answer: `item` when a scan starts, the first of the list when it is read."""
    held = body.get(key)
    item = held[0] if isinstance(held, list) and held else held
    if not isinstance(item, dict) or not isinstance(item.get("status"), str):
        raise SourceError("Icypeas sent an answer with no search item in it", retry=False)
    return item


def addresses(item: dict[str, Any], fetched: datetime) -> list[ContactValue]:
    """The addresses of a finished scan that Icypeas is confident enough of."""
    results = item.get("results")
    listed = results.get("emails") if isinstance(results, dict) else None
    found = []
    for entry in listed if isinstance(listed, list) else []:
        value = entry.get("email") if isinstance(entry, dict) else None
        if isinstance(value, str) and confident(CONFIDENCE.get(entry.get("certainty"))):
            found.append(ContactValue(value=value.lower(), source=NAME, fetched_at=fetched.date()))
    return found


class IcypeasFinder:
    """`EmailFinder` on the platform's Icypeas key. A domain scan names no person."""

    name = NAME
    spec = SPEC
    returns_role_addresses = True

    def __init__(
        self,
        api_key: str,
        *,
        now=lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._key = api_key
        self._now = now
        self._sleep = sleep

    async def _post(self, ctx: CallContext, url: str, body: dict[str, Any], key: str) -> dict[str, Any]:
        status, answer = await json_call(
            ctx.http, "POST", url, vendor="Icypeas", timeout_s=SPEC.timeout_s,
            json=body, headers={KEY_HEADER: self._key},
        )  # fmt: skip
        _refuse(status)
        if answer.get("success") is False:
            raise SourceError("Icypeas did not accept the request", retry=False)
        return _item(answer, key)

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]:
        item = await self._post(ctx, START_URL, {"domainOrCompany": domain}, "item")
        scan_id = item.get("_id")
        for delay in UNVERIFIED_POLL_DELAYS_S:
            if item["status"] not in PENDING:
                break
            await self._sleep(delay)
            item = await self._post(ctx, READ_URL, {"id": scan_id}, UNVERIFIED_ITEMS_KEY)
        status = item["status"]
        if status in FOUND:
            return addresses(item, self._now())
        if status in NOTHING:
            return []
        if status == OUT_OF_CREDITS:
            raise SourceRejected("Icypeas has no credits left for the platform's key")
        if status in PENDING:
            raise SourceError("Icypeas had not finished the scan in time", retry=True)
        raise SourceError(f"Icypeas ended the scan as {status[:40]}", retry=False)
