"""Findymail's domain search as a `find_email` connector: the addresses of a domain's owners and founders.

Built from Findymail's API reference (one page), read 2026-12-07, and never run against Findymail
(`verified=False`). The domain search looks people up by role, so its addresses are named people's
(`personal = True`): the chain asks it only for a search that keeps personal addresses. The reference
marks this endpoint deprecated; what it left open is a constant named `UNVERIFIED_*` below.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from prospektor.core.emails import clean_email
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

NAME = "findymail"
KEY_ENV = "PROSPEKTOR_FINDYMAIL_API_KEY"
URL = "https://app.findymail.com/api/search/domain"
# At most three; the reference gives "CEO" and "Founder" as examples and lists no allowed values.
ROLES = ("Owner", "Founder", "CEO")
# The Starter plan, $99 for 5,000 finder credits (https://www.findymail.com/pricing/). A miss is free.
USD_PER_1000 = Decimal("19.8")
# 10 simultaneous domain searches is the documented cap; a TARGET under it.
CONCURRENCY = 5
REFUSED = frozenset({401, 402, 403, 423})  # bad key, no credits, forbidden, subscription paused
# UNVERIFIED: what a domain with nobody found answers. 404 is read as an empty answer.
UNVERIFIED_NOTHING = 404

SPEC = SourceSpec(
    name=NAME,
    kind="live",
    capabilities=frozenset({Capability.FIND_EMAIL}),
    provides=frozenset({Provides.EMAIL}),
    credential=CredentialSpec(scope="platform", env_var=KEY_ENV),
    cost=CostModel(
        unit="lookup", usd_per_1000=USD_PER_1000, billed_to="platform", source_url="https://www.findymail.com/pricing/"
    ),
    rate_limit=RateLimit(requests_per_second=2.0, concurrency=CONCURRENCY, bucket="platform"),
    timeout_s=60.0,  # ESTIMATE
    licence=Licence(name="Findymail Terms", url="https://www.findymail.com/terms/", resale="unconfirmed"),
    data_scope="shared",
    default_enabled=False,
    verified=False,
)


def addresses(body: dict[str, Any], fetched: datetime) -> list[ContactValue]:
    """The contacts' addresses; a contact with none is skipped."""
    listed = body.get("contacts")
    found = []
    for contact in listed if isinstance(listed, list) else []:
        value = contact.get("email") if isinstance(contact, dict) else None
        if isinstance(value, str) and (email := clean_email(value)):
            found.append(ContactValue(value=email, source=NAME, fetched_at=fetched.date(), kind="personal"))
    return found


class FindymailFinder:
    """`EmailFinder` on the platform's Findymail key. Its addresses are named people's."""

    name = NAME
    spec = SPEC
    personal = True

    def __init__(self, api_key: str, *, now=lambda: datetime.now(UTC)):
        self._key = api_key
        self._now = now

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]:
        status, body = await json_call(
            ctx.http, "POST", URL, vendor="Findymail", timeout_s=SPEC.timeout_s,
            json={"domain": domain, "roles": list(ROLES)}, headers={"Authorization": f"Bearer {self._key}"},
        )  # fmt: skip
        if status == 200:
            return addresses(body, self._now())
        if status == UNVERIFIED_NOTHING:
            return []
        if status in REFUSED:
            raise SourceRejected(f"Findymail refused the key ({status})")
        if status == 429 or status >= 500:
            raise SourceError(f"Findymail is busy ({status})", retry=True)
        raise SourceError(f"Findymail refused the request ({status})", retry=False)
