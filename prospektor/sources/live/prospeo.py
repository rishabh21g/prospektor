"""`prospeo`: one owner-like person's verified work address at a lead's domain.

Built from Prospeo's API reference (https://prospeo.io/api-docs), read 2026-12-07, and never run
against Prospeo (`verified=False`). Prospeo has no domain search any more: a person is found with
Search Person (filtered to the company's website) and their address revealed with Enrich Person.
Both answers are a named person's, so the address is personal.

Two ways in: `ProspeoFinder`, a `find_email` link on a key from the environment (the CLI, the MCP
server, a platform key), and `ProspeoConnector`, the `enrich_place` source on an organisation's own key.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx

from prospektor.core.emails import clean_email, email_domain
from prospektor.core.normalize import domain_of
from prospektor.sources.base import CallContext, CostEstimate, PlaceQuery
from prospektor.sources.enrichment import Enrichment, LeadView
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

NAME = "prospeo"
KEY_ENV = "PROSPEKTOR_PROSPEO_API_KEY"
API = "https://api.prospeo.io"
SEARCH = f"{API}/search-person"
ENRICH = f"{API}/enrich-person"
ACCOUNT = f"{API}/account-information"  # free: what a key is checked with
KEY_HEADER = "X-KEY"
# One search page (1 credit when it lists anyone) and one reveal (1 credit, free when nothing is found).
REQUESTS_PER_LOOKUP = 2
# The Starter plan, $49 for 2,000 credits, at two credits a lookup (help.prospeo.io plans and pricing).
USD_PER_1000 = Decimal("49")
# Errors are HTTP 400 with an `error_code`; these mean the key will not be served.
REFUSED = frozenset({"INVALID_API_KEY", "INSUFFICIENT_CREDITS", "PLAN_REQUIRED"})
NOTHING = frozenset({"NO_MATCH", "NO_RESULTS"})
BUSY = frozenset({"SERVICE_TEMPORARILY_UNAVAILABLE", "INTERNAL_ERROR"})
VERIFIED = "VERIFIED"
# Titles that mark the person who answers for a small business; the first such person is asked about.
OWNER_TITLES = ("owner", "founder", "ceo", "managing director", "director", "principal", "partner", "president")
# Search Person on the Starter plan: 1 request a second.
RATE = RateLimit(requests_per_second=1.0, concurrency=1, bucket="credential")
LICENCE = Licence(
    name="Prospeo Terms of Service (results are for the account holder's own use)",
    url="https://prospeo.io/terms", resale="org_only",
)  # fmt: skip


def _refuse(status: int, body: dict[str, Any]) -> None:
    """Raise for an error answer. Returns for a success and for an answer with nothing in it."""
    code = str(body.get("error_code") or "")[:40]
    if status == 429 or code in BUSY or status >= 500:
        raise SourceError(f"Prospeo is busy ({status} {code})", retry=True)
    if code in REFUSED or status == 401:
        raise SourceRejected(f"Prospeo refused the key ({code or status})")
    if code in NOTHING:
        return
    if status != 200 or body.get("error") is True:
        raise SourceError(f"Prospeo refused the request ({status} {code})", retry=False)


async def _post(http: httpx.AsyncClient, key: str, url: str, body: dict[str, Any]) -> dict[str, Any] | None:
    status, answer = await json_call(
        http, "POST", url, vendor="Prospeo", timeout_s=20.0, json=body, headers={KEY_HEADER: key}
    )
    _refuse(status, answer)
    return None if answer.get("error") is True else answer


def _candidate(results: Any) -> str | None:
    """The person to reveal: the first with an owner-like title, else the first listed."""
    entries = results if isinstance(results, list) else []
    people = [entry.get("person") for entry in entries if isinstance(entry, dict)]
    people = [person for person in people if isinstance(person, dict) and person.get("person_id")]
    titled = (p for p in people if any(word in str(p.get("current_job_title") or "").lower() for word in OWNER_TITLES))
    chosen = next(titled, people[0] if people else None)
    return str(chosen["person_id"]) if chosen else None


def address(person: dict[str, Any], domain: str) -> str | None:
    """The person's verified, revealed address, only when it is at the lead's own domain."""
    held = person.get("email")
    if not isinstance(held, dict) or held.get("status") != VERIFIED or held.get("revealed") is False:
        return None
    value = str(held.get("email") or "")
    email = None if "*" in value else clean_email(value)
    return email if email and domain_of(email_domain(email)) == domain else None


async def lookup(http: httpx.AsyncClient, key: str, domain: str) -> tuple[str, dict[str, Any]] | None:
    """One person's address at the domain and what Prospeo says of them; None when it knows nobody."""
    listed = await _post(http, key, SEARCH, {"page": 1, "filters": {"company": {"websites": {"include": [domain]}}}})
    person_id = _candidate((listed or {}).get("results", []))
    if person_id is None:
        return None
    enriched = await _post(http, key, ENRICH, {"only_verified_email": True, "data": {"person_id": person_id}})
    person = (enriched or {}).get("person")
    if not isinstance(person, dict) or not (email := address(person, domain)):
        return None
    return email, person


class ProspeoFinder:
    """`EmailFinder` on a Prospeo key from the environment. Its addresses are named people's."""

    name = NAME
    personal = True
    spec = SourceSpec(
        name=NAME,
        kind="live",
        capabilities=frozenset({Capability.FIND_EMAIL}),
        provides=frozenset({Provides.EMAIL}),
        credential=CredentialSpec(scope="platform", env_var=KEY_ENV),
        cost=CostModel(
            unit="lookup", usd_per_1000=USD_PER_1000, billed_to="platform", source_url="https://prospeo.io/pricing"
        ),
        rate_limit=RATE.model_copy(update={"bucket": "platform"}),
        timeout_s=20.0,  # ESTIMATE
        licence=LICENCE,
        data_scope="shared",
        default_enabled=False,
        verified=False,
    )

    def __init__(self, api_key: str, *, now=lambda: datetime.now(UTC)):
        self._key = api_key
        self._now = now

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]:
        found = await lookup(ctx.http, self._key, domain)
        if found is None:
            return []
        return [ContactValue(value=found[0], source=NAME, fetched_at=self._now().date(), kind="personal")]


class ProspeoConnector:
    """`enrich_place` on the organisation's own Prospeo key. Asked only for a lead that keeps personal addresses."""

    spec = SourceSpec(
        name=NAME,
        kind="live",
        capabilities=frozenset({Capability.ENRICH_PLACE}),
        provides=frozenset({Provides.EMAIL}),
        credential=CredentialSpec(scope="org", provider=NAME),
        # Prospeo credits: what one costs in dollars depends on the customer's plan and is not guessed.
        cost=CostModel(unit="lookup", usd_per_1000=None, billed_to="org", source_url="https://prospeo.io/pricing"),
        rate_limit=RATE,
        timeout_s=20.0,  # ESTIMATE
        licence=LICENCE,
        data_scope="org",
        default_enabled=False,
        verified=False,
    )

    def __init__(
        self,
        *,
        client: Callable[[], httpx.AsyncClient] = httpx.AsyncClient,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._client = client  # only `check` opens one; a search uses the caller's
        self._now = now

    async def check(self, credential: str, http: httpx.AsyncClient | None = None) -> None:
        """The account read: free of charge. Raises SourceRejected for a key Prospeo will not serve."""
        if http is not None:
            await self._account(http, credential)
            return
        async with self._client() as opened:
            await self._account(opened, credential)

    async def _account(self, http: httpx.AsyncClient, credential: str) -> None:
        status, body = await json_call(
            http, "GET", ACCOUNT, vendor="Prospeo", timeout_s=self.spec.timeout_s, headers={KEY_HEADER: credential}
        )
        _refuse(status, body)

    def estimate(self, query: PlaceQuery) -> CostEstimate:
        places = query.expected_places if query.limit is None else min(query.expected_places or query.limit, query.limit)
        return CostEstimate(requests_min=0, requests_max=(places or 0) * REQUESTS_PER_LOOKUP)

    def requests_for(self, lead: LeadView) -> int:
        return REQUESTS_PER_LOOKUP if lead.people else 0

    async def enrich(self, lead: LeadView, ctx: CallContext) -> Enrichment | None:
        """None for a lead that keeps no personal address, and when Prospeo knows nobody at the domain."""
        if not lead.people:
            return None
        if not ctx.credential:
            raise SourceRejected("prospeo runs on the organisation's own key, and none was given")
        if self._now() >= ctx.deadline:
            raise SourceError("the task's deadline passed before Prospeo was asked", retry=False)
        ctx.budget.spend(REQUESTS_PER_LOOKUP)
        found = await lookup(ctx.http, ctx.credential, lead.domain)
        if found is None:
            return None
        email, person = found
        named = (("name", person.get("full_name")), ("title", person.get("current_job_title")))
        attributes = {"person": {key: value for key, value in named if value}}
        return Enrichment(
            record_id=str(person.get("person_id") or email),
            emails=[ContactValue(value=email, source=NAME, fetched_at=self._now().date(), kind="personal")],
            attributes=attributes,
        )

    async def aclose(self) -> None:
        return None
