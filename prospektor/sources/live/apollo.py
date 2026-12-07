"""`apollo`: company details for a lead's domain and, when asked, one named person there, on the
org's own Apollo connection.

Built from Apollo's reference pages as read on 2026-10-08 and never run against Apollo. Whatever
those pages do not settle is a constant below marked as not yet confirmed live. What comes back is the connecting
organisation's alone: Apollo's terms (3(e)) forbid passing it to a third party.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from prospektor.core.emails import clean_email, email_domain
from prospektor.core.normalize import domain_of, e164
from prospektor.sources.base import CallContext, CostEstimate, PlaceQuery
from prospektor.sources.enrichment import Enrichment, LeadView
from prospektor.sources.errors import SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.record import ContactValue
from prospektor.sources.spec import (
    Capability,
    CostModel,
    CredentialSpec,
    Licence,
    Provides,
    RateLimit,
    SourceSpec,
)

SOURCE = "apollo"
# https://docs.apollo.io/reference/organization-enrichment, read 2026-10-08: GET, `domain` in the
# query, 1 credit per organisation, OAuth scope `organizations_enrich`.
API = "https://api.apollo.io/api/v1"
ORGANIZATION = f"{API}/organizations/enrich"
# https://docs.apollo.io/reference/people-api-search, read 2026-10-08: POST with query parameters,
# 0 credits, no emails or phones, OAuth scope `mixed_people_api_search` (a pasted key must be a master key).
PEOPLE = f"{API}/mixed_people/api_search"
# https://docs.apollo.io/reference/people-enrichment, read 2026-10-08: POST with query parameters, 1 credit
# when an email or demographics are found and 0 when nothing is, OAuth scope `people_match`.
MATCH = f"{API}/people/match"
PROFILE = f"{API}/users/api_profile"  # 0 credits; what the push provider validates a connection with

# What the partner OAuth app must hold for this connector, beside the push scopes (PROSPEKTOR_APOLLO_SCOPES).
OAUTH_SCOPES = ("organizations_enrich", "mixed_people_api_search", "people_match")

# An OAuth connection hands its access token over in this form; anything else is a pasted API key.
BEARER = "Bearer "
REQUESTS_FOR_COMPANY = 1
REQUESTS_FOR_PERSON = 2  # one free search, one match
CREDITS_PER_COMPANY = 1
CREDITS_PER_PERSON = 1
# The search's seniority values that mean "owner-like", from the people-search page's list.
OWNER_SENIORITIES = ("owner", "founder", "c_suite", "partner")
PEOPLE_PER_PAGE = 10

# Not yet confirmed live: the page does not show the answer for a domain Apollo does not know. A missing or null
# `organization`, and HTTP 404 or 422, are all read as "no match" and cost the lead nothing more.
NO_MATCH_STATUSES = frozenset({404, 422})
# Not yet confirmed live: whether Apollo answers for the domain asked or for a parent's. An answer whose
# `primary_domain` is another registered domain is treated as no match, so no other company's phone is attached.
REQUIRE_SAME_DOMAIN = True
# Not yet confirmed live: the placeholder Apollo is said to return for an address the plan may not see. Never stored.
LOCKED_EMAIL_PREFIX = "email_not_unlocked@"
# Not yet confirmed live: the `email_status` values. Only an address Apollo itself calls unavailable is dropped.
UNUSABLE_EMAIL_STATUSES = frozenset({"unavailable", "bounced"})
# Not yet confirmed live: "out of credits" is not documented. 402 and 403 are both read as a refusal for this search.
REFUSED_STATUSES = frozenset({401, 402, 403})
# An estimate: well inside the Free plan's 50 enrichment requests a minute
# (https://docs.apollo.io/reference/rate-limits, read 2026-10-08; paid plans: 1,000 a minute).
RATE = RateLimit(requests_per_second=0.75, concurrency=2, bucket="credential")
# Not yet confirmed live: the organisation fields kept, by the names on the enrichment page. Nothing else is stored.
FIRMOGRAPHICS = (
    "estimated_num_employees", "industry", "founded_year", "annual_revenue", "linkedin_url",
    "city", "state", "country", "postal_code",
)  # fmt: skip
TECHNOLOGIES_KEPT = 25


def credential_of(access_token: str | None, api_key: str | None) -> str | None:
    """A connection's credential as `CallContext.credential` carries it."""
    if api_key:
        return api_key
    return f"{BEARER}{access_token}" if access_token else None


def _headers(credential: str) -> dict[str, str]:
    if credential.startswith(BEARER):
        return {"Authorization": credential}
    return {"x-api-key": credential}


def _said(response: httpx.Response, credential: str) -> str:
    try:
        body = response.json()
    except ValueError:
        body = None
    text = str((body or {}).get("error") or (body or {}).get("message") or "") if isinstance(body, dict) else ""
    secret = credential.removeprefix(BEARER)
    return f"{response.status_code}: {text[:200]}".replace(secret, "[key]") if secret else f"{response.status_code}"


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers.get("retry-after", ""))
    except ValueError:
        return None


def _organization(body: Any, domain: str) -> dict[str, Any] | None:
    found = body.get("organization") if isinstance(body, dict) else None
    if not isinstance(found, dict) or not found.get("id"):
        return None
    theirs = domain_of(str(found.get("primary_domain") or "")) or domain_of(str(found.get("website_url") or ""))
    if REQUIRE_SAME_DOMAIN and theirs and theirs != domain:
        return None
    return found


def _phone(found: dict[str, Any], country: str | None) -> str | None:
    primary = found.get("primary_phone")
    candidates = [
        primary.get("sanitized_number") if isinstance(primary, dict) else None,
        primary.get("number") if isinstance(primary, dict) else None,
        found.get("sanitized_phone"),
        found.get("phone"),
    ]
    return next((number for raw in candidates if raw and (number := e164(str(raw), country))), None)


def _firmographics(found: dict[str, Any]) -> dict[str, Any]:
    kept = {name: found[name] for name in FIRMOGRAPHICS if found.get(name) not in (None, "", [])}
    technologies = found.get("technology_names")
    if isinstance(technologies, list) and technologies:
        kept["technology_names"] = [str(name) for name in technologies[:TECHNOLOGIES_KEPT]]
    return kept


def _person_email(person: dict[str, Any], domain: str) -> str | None:
    """The person's address, only when it is at the lead's own domain and Apollo does not call it unusable."""
    raw = str(person.get("email") or "")
    if raw.startswith(LOCKED_EMAIL_PREFIX) or str(person.get("email_status") or "").lower() in UNUSABLE_EMAIL_STATUSES:
        return None
    email = clean_email(raw)
    return email if email and domain_of(email_domain(email)) == domain else None


class ApolloConnector:
    # The credential is the org's Apollo connection, the one a push uses: there is
    # no key of this source's own, so `PUT /sources/apollo/credentials` is refused.
    shares_connection = True

    spec = SourceSpec(
        name=SOURCE,
        kind="live",
        capabilities=frozenset({Capability.ENRICH_PLACE}),
        provides=frozenset({Provides.PHONE, Provides.EMAIL, Provides.FIRMOGRAPHICS}),
        credential=CredentialSpec(scope="org", provider=SOURCE),
        # Apollo credits; what one costs in dollars depends on the customer's plan and is not guessed.
        cost=CostModel(
            unit="lookup", usd_per_1000=None, billed_to="org",
            source_url="https://docs.apollo.io/reference/organization-enrichment",
        ),  # fmt: skip
        rate_limit=RATE,
        timeout_s=20.0,  # ESTIMATE
        licence=Licence(
            name="Apollo Terms of Service (results are for the connecting organisation's own use)",
            url="https://www.apollo.io/terms",
            resale="org_only",
        ),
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

    # One request

    async def _send(
        self, http: httpx.AsyncClient, credential: str, method: str, url: str, params: list[tuple[str, str]]
    ) -> httpx.Response:
        # The credential travels in a header, never in the URL.
        try:
            response = await http.request(
                method, url, params=params, headers=_headers(credential), timeout=self.spec.timeout_s
            )
        except httpx.TimeoutException:
            raise SourceError("Apollo did not answer in time", retry=True) from None
        except httpx.HTTPError:
            raise SourceError("Apollo could not be reached", retry=True) from None
        status = response.status_code
        if status in REFUSED_STATUSES:
            raise SourceRejected(f"Apollo refused the connection ({_said(response, credential)})")
        if status == 429 or status >= 500:
            raise SourceError(
                f"Apollo is busy ({_said(response, credential)})", retry=True, retry_after_s=_retry_after(response)
            )
        return response

    async def _ask(
        self, ctx: CallContext, method: str, url: str, params: list[tuple[str, str]]
    ) -> dict[str, Any] | None:
        """One counted request. None when Apollo has nothing for what was asked."""
        if self._now() >= ctx.deadline:
            raise SourceError("the task's deadline passed before Apollo was asked", retry=False)
        ctx.budget.spend(1)
        response = await self._send(ctx.http, ctx.credential or "", method, url, params)
        if response.status_code in NO_MATCH_STATUSES:
            return None
        if response.status_code != 200:
            raise SourceError(f"Apollo refused the request ({_said(response, ctx.credential or '')})", retry=False)
        try:
            answer = response.json()
        except ValueError:
            raise SourceError("Apollo sent an answer that is not JSON", retry=False) from None
        return answer if isinstance(answer, dict) else None

    # The contract

    async def check(self, credential: str, http: httpx.AsyncClient | None = None) -> None:
        """The profile read: free of charge. Raises SourceRejected for a credential Apollo will not serve."""
        if http is not None:
            await self._send(http, credential, "GET", PROFILE, [])
            return
        async with self._client() as opened:
            await self._send(opened, credential, "GET", PROFILE, [])

    def estimate(self, query: PlaceQuery) -> CostEstimate:
        """At most one company request per place the open sources hold; none for a lead with an address
        or without a domain. Dollars are not estimated: Apollo bills in credits."""
        places = query.expected_places if query.limit is None else min(query.expected_places or query.limit, query.limit)
        return CostEstimate(requests_min=0, requests_max=(places or 0) * REQUESTS_FOR_COMPANY)

    def credential(self, held: Any) -> str | None:
        """What `CallContext.credential` carries for an opened connection (`integrations.provider.Credentials`)."""
        return credential_of(held.access_token, held.api_key)

    def requests_for(self, lead: LeadView) -> int:
        """The most requests one lead can take: what the caller reserves under the caps before `enrich`."""
        return REQUESTS_FOR_COMPANY + (REQUESTS_FOR_PERSON if lead.people else 0)

    async def enrich(self, lead: LeadView, ctx: CallContext) -> Enrichment | None:
        """None when Apollo does not know the domain. A person is looked up only when the lead asks for one."""
        if not ctx.credential:
            raise SourceRejected("apollo runs on the organisation's own connection, and none was given")
        if not ctx.budget.capped:
            raise SourceBudgetExceeded("apollo does not run without a request cap")
        answer = await self._ask(ctx, "GET", ORGANIZATION, [("domain", lead.domain)])
        found = _organization(answer, lead.domain)
        if found is None:
            return None
        today = self._now().date()
        phone = _phone(found, lead.country)
        result = Enrichment(
            record_id=str(found["id"]),
            phones=[ContactValue(value=phone, source=SOURCE, fetched_at=today)] if phone else [],
            attributes=_firmographics(found),
        )
        if lead.people:
            await self._add_person(lead, ctx, result)
        return result

    async def _add_person(self, lead: LeadView, ctx: CallContext, result: Enrichment) -> None:
        """One owner-like person Apollo holds an address for. A failure here keeps the company's answer."""
        try:
            person = await self._person(lead, ctx)
        except (SourceError, SourceBudgetExceeded, SourceRejected):
            # Refused here (a scope or a plan without the people endpoints) is not a refusal of the company read.
            return
        email = _person_email(person, lead.domain) if person else None
        if not email:
            return
        result.emails.append(ContactValue(value=email, source=SOURCE, fetched_at=self._now().date(), kind="personal"))
        name = person.get("name") or " ".join(filter(None, (person.get("first_name"), person.get("last_name"))))
        result.attributes["person"] = {
            key: value for key, value in (("name", name), ("title", person.get("title"))) if value
        }

    async def _person(self, lead: LeadView, ctx: CallContext) -> dict[str, Any] | None:
        asked = [("q_organization_domains_list[]", lead.domain), ("per_page", str(PEOPLE_PER_PAGE)), ("page", "1")]
        asked += [("person_seniorities[]", seniority) for seniority in OWNER_SENIORITIES]
        listed = await self._ask(ctx, "POST", PEOPLE, asked)
        people = (listed or {}).get("people")
        candidate = next(
            (p for p in people or [] if isinstance(p, dict) and p.get("id") and p.get("has_email")), None
        )
        if candidate is None:
            return None
        # `reveal_personal_emails` and `reveal_phone_number` are never sent: work addresses only, no mobile.
        matched = await self._ask(ctx, "POST", MATCH, [("id", str(candidate["id"]))])
        person = (matched or {}).get("person")
        return person if isinstance(person, dict) else None

    async def aclose(self) -> None:
        return None
