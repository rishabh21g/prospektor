"""A stand-in for Apollo's enrichment endpoints behind `httpx.MockTransport`, and the seams of
`pipeline.enriching.OrgEnricher` in memory. No network, no real credential."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from prospektor.pipeline.enriching import OrgEnricher
from prospektor.pipeline.models import Search
from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.enablement import OrgSourceState
from prospektor.sources.live.apollo import MATCH, ORGANIZATION, PEOPLE, PROFILE, ApolloConnector
from prospektor.storage import source_calls

TOKEN = "Bearer test-token-not-a-real-one"
CONNECTION = "conn_apollo_a"
DOMAIN = "smile.com.au"


def organization(domain: str = DOMAIN, **fields: Any) -> dict[str, Any]:
    """An organisation as the enrichment page lists its fields."""
    return {
        "id": f"org-{domain}", "name": "Smile Dental", "primary_domain": domain, "website_url": f"http://www.{domain}",
        "primary_phone": {"number": "+61 2 9000 1111", "sanitized_number": "+61290001111"},
        "estimated_num_employees": 12, "industry": "medical practice", "founded_year": 2009,
        "linkedin_url": "http://www.linkedin.com/company/smile", "technology_names": ["Shopify"],
        "short_description": "never stored",
    } | fields  # fmt: skip


def person(person_id: str = "p1", email: str | None = f"jane.smith@{DOMAIN}", **fields: Any) -> dict[str, Any]:
    return {"id": person_id, "first_name": "Jane", "last_name": "Smith", "name": "Jane Smith", "title": "Owner",
            "email": email, "email_status": "verified"} | fields  # fmt: skip


@dataclass
class FakeApollo:
    """Answers by domain. `people` are what a match reveals; the search lists them without an address."""

    organizations: dict[str, dict[str, Any]] = field(default_factory=lambda: {DOMAIN: organization()})
    people: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    credential: str = TOKEN
    requests: list[dict[str, Any]] = field(default_factory=list)
    fail_next: list[httpx.Response] = field(default_factory=list)
    refuse_people: bool = False

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def paths(self) -> list[str]:
        return [request["path"] for request in self.requests]

    def _answer(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url.copy_with(query=None))
        params = request.url.params
        sent = request.headers.get("Authorization") or request.headers.get("x-api-key")
        assert self.credential.removeprefix("Bearer ") not in str(request.url)
        self.requests.append({"path": url, "method": request.method, "params": params.multi_items(), "sent": sent,
                              "header": "Authorization" if "Authorization" in request.headers else "x-api-key"})  # fmt: skip
        if self.fail_next:
            return self.fail_next.pop(0)
        if sent != self.credential:
            return httpx.Response(401, json={"error": "Invalid access credentials."})
        if url == PROFILE:
            return httpx.Response(200, json={"id": "user_1", "team_id": "team_1"})
        if url == ORGANIZATION and request.method == "GET":
            return httpx.Response(200, json={"organization": self.organizations.get(params["domain"])})
        if self.refuse_people:
            return httpx.Response(403, json={"error": "This endpoint is not available on your plan."})
        if url == PEOPLE and request.method == "POST":
            known = self.people.get(params["q_organization_domains_list[]"], [])
            listed = [{"id": p["id"], "first_name": p["first_name"], "last_name_obfuscated": "S***h",
                       "title": p["title"], "has_email": bool(p["email"])} for p in known]  # fmt: skip
            return httpx.Response(200, json={"people": listed, "total_entries": len(listed)})
        if url == MATCH and request.method == "POST":
            found = next((p for group in self.people.values() for p in group if p["id"] == params["id"]), None)
            return httpx.Response(200, json={"person": found})
        return httpx.Response(404, json={"error": "not found"})


def context(apollo: FakeApollo, *, max_calls: int | None = 10, credential: str | None = TOKEN) -> CallContext:
    return CallContext(
        org_id="org_a", search_id="srch_1", budget=Budget("apollo", max_calls),
        deadline=datetime.now(UTC) + timedelta(minutes=5), http=apollo.client(), credential=credential,
    )  # fmt: skip


@dataclass
class MemoryCaps:
    """`storage.source_calls` in memory: one search's count and the org's month, shared by its tasks."""

    month: int = 0
    search: int = 0
    reserved: list[int] = field(default_factory=list)
    returned: list[int] = field(default_factory=list)

    async def reserve(self, calls: int, *, search_cap: int, month_cap: int | None) -> str | None:
        if month_cap is not None and self.month + calls > month_cap:
            return source_calls.MONTH_CAP
        if self.search + calls > search_cap:
            return source_calls.SEARCH_CAP
        self.month += calls
        self.search += calls
        self.reserved.append(calls)
        return None

    async def hand_back(self, calls: int) -> None:
        if calls > 0:
            self.month -= calls
            self.search -= calls
            self.returned.append(calls)


READY = OrgSourceState(
    enabled=True, connection_id=CONNECTION, connection_status="active", settings={"max_calls_per_search": 50}
)


@dataclass
class MemoryOrg:
    """The org's rows for the source, and its credential."""

    state_: OrgSourceState = READY
    credential_: str | Exception = TOKEN
    opened: int = 0
    flagged: int = 0
    caps: MemoryCaps | None = None

    async def state(self) -> tuple[OrgSourceState, int]:
        return self.state_, self.caps.month if self.caps else 0

    async def credential(self, state: OrgSourceState) -> str:
        self.opened += 1
        if isinstance(self.credential_, Exception):
            raise self.credential_
        return self.credential_

    async def rejected(self, state: OrgSourceState) -> None:
        self.flagged += 1


@asynccontextmanager
async def open_slot():
    yield


def enricher(
    apollo: FakeApollo, search: Search, *, org: MemoryOrg | None = None, caps: MemoryCaps | None = None,
    available: bool = True, connector: Any = None, **fields: Any,
) -> OrgEnricher:  # fmt: skip
    caps = caps if caps is not None else MemoryCaps()
    org = org if org is not None else MemoryOrg()
    org.caps = caps
    return OrgEnricher(
        connector=connector or ApolloConnector(), search=search, org_id="org_a", available=available, org=org,
        caps=caps, http=apollo.client(), deadline=datetime.now(UTC) + timedelta(minutes=5), slot=open_slot, **fields,
    )  # fmt: skip
