"""Anymail Finder's company search as a `find_email` connector: the role addresses it knows for a domain.

Built from Anymail Finder's API reference and OpenAPI document, read 2026-12-07, and never run against
it (`verified=False`). What those pages left open is a constant named `UNVERIFIED_*` below.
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

NAME = "anymailfinder"
KEY_ENV = "PROSPEKTOR_ANYMAILFINDER_API_KEY"
URL = "https://api.anymailfinder.com/v5.1/find-email/company"
KEY_HEADER = "Authorization"  # the raw key, no scheme word
# Shared inboxes only: the shared cache holds no named person's address.
EMAIL_TYPE = "generic"
FOUND = "valid"  # the only status that is charged; `not_found` and `blacklisted` are free answers
# The search blocks until it is done; the reference recommends allowing 180 seconds.
TIMEOUT_S = 180.0
# "Valid" is the vendor's own SMTP check; there is no per-address score.
CONFIDENCE = 0.9
# UNVERIFIED: the pricing page shows no USD for this location; $799 for 100,000 credits is a third party's figure.
UNVERIFIED_USD_PER_1000 = Decimal("8")
# No rate limit is documented ("None"): this is a TARGET.
REQUESTS_PER_SECOND = 5.0

SPEC = SourceSpec(
    name=NAME,
    kind="live",
    capabilities=frozenset({Capability.FIND_EMAIL}),
    provides=frozenset({Provides.EMAIL}),
    credential=CredentialSpec(scope="platform", env_var=KEY_ENV),
    cost=CostModel(
        unit="lookup", usd_per_1000=UNVERIFIED_USD_PER_1000, billed_to="platform",
        source_url="https://anymailfinder.com/pricing",
    ),  # fmt: skip
    rate_limit=RateLimit(requests_per_second=REQUESTS_PER_SECOND, concurrency=5, bucket="platform"),
    timeout_s=TIMEOUT_S,
    licence=Licence(name="Anymail Finder Terms", url="https://anymailfinder.com/terms", resale="unconfirmed"),
    data_scope="shared",
    default_enabled=False,
    verified=False,
)


def addresses(body: dict[str, Any], fetched: datetime) -> list[ContactValue]:
    """The addresses of a `valid` answer. Any other status is an answer with nothing in it."""
    if body.get("email_status") != FOUND:
        return []
    listed = body.get("valid_emails") or body.get("emails")
    cleaned = (clean_email(value) for value in listed if isinstance(value, str)) if isinstance(listed, list) else ()
    found = dict.fromkeys(email for email in cleaned if email)
    return [ContactValue(value=email, source=NAME, fetched_at=fetched.date(), kind=EMAIL_TYPE) for email in found]


def _reason(body: dict[str, Any]) -> str:
    return str(body.get("error") or "no reason given")[:80]


class AnymailFinder:
    """`EmailFinder` on the platform's Anymail Finder key. It asks for shared inboxes, not people."""

    name = NAME
    spec = SPEC
    returns_role_addresses = True

    def __init__(self, api_key: str, *, now=lambda: datetime.now(UTC)):
        self._key = api_key
        self._now = now

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]:
        status, body = await json_call(
            ctx.http, "POST", URL, vendor="Anymail Finder", timeout_s=SPEC.timeout_s,
            json={"domain": domain, "email_type": EMAIL_TYPE}, headers={KEY_HEADER: self._key},
        )  # fmt: skip
        if status == 200:
            return addresses(body, self._now())
        if status in (401, 402):
            raise SourceRejected(f"Anymail Finder refused the key ({status}: {_reason(body)})")
        if status == 429 or status >= 500:
            raise SourceError(f"Anymail Finder is busy ({status})", retry=True)
        raise SourceError(f"Anymail Finder refused the request ({status}: {_reason(body)})", retry=False)
