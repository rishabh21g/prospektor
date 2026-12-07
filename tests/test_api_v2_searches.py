"""The search, category, estimate and credit endpoints of API v2.

Two halves. The first needs no service: shapes, parameter rules, the access matrix read from the
reference, and the handlers over fakes. The second runs through `create_app()` on a real Postgres as
the `prospektor_api` role and is skipped unless `PROSPEKTOR_TEST_DATABASE_URL` is set.
"""

import asyncio
import json
import re
import secrets
import typing
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from api_v2_contract import ENDPOINTS, Endpoint
from fastapi.params import Depends as DependsParam
from fastapi.routing import iter_route_contexts
from lake_fixtures import RELEASE, overture_row, write_region_file
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from test_api_v2_core import ORIGIN, FakeSessions, error_of, make_settings

from prospektor import tasks
from prospektor.core import credits, ids
from prospektor.core.models import BBox, Region
from prospektor.core.principal import Principal
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.db import models
from prospektor.db.engine import create_engine, create_session_factory, set_org
from prospektor.discovery import photon
from prospektor.discovery.geocode import RegionNotFound
from prospektor.interfaces.api_v2 import estimates, seams
from prospektor.interfaces.api_v2.app import create_app
from prospektor.interfaces.api_v2.deps import access_of
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.middleware.csrf import csrf_token
from prospektor.interfaces.api_v2.policy import API_PREFIX, DEFAULT_POLICY, SAFE_METHODS
from prospektor.interfaces.api_v2.presenters.searches import progress_of, search_of, suggestions_of
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.routers import categories as categories_router
from prospektor.interfaces.api_v2.routers import searches as searches_router
from prospektor.interfaces.api_v2.routers.searches import (
    SearchQuotas,
    check_categories,
    check_features,
    check_params,
    get_quotas,
    stage_search,
)
from prospektor.interfaces.api_v2.schemas.searches import SearchParams
from prospektor.interfaces.api_v2.sse import MemoryChannel, StreamTimings
from prospektor.interfaces.api_v2.streams import PER_USER, OpenStreams, holders_of
from prospektor.pipeline.events import StageProgress, StageStarted
from prospektor.pipeline.models import Place
from prospektor.storage import credit_reads, search_edits, search_reads
from prospektor.storage.events import PgEvents
from prospektor.storage.idempotency import MemoryIdempotencyStore, PgIdempotencyStore
from prospektor.storage.protocol import PLAN, TaskKey
from prospektor.storage.search_reads import LeadCounts, Live, SearchFilter, StageCount
from prospektor.workers.submit import CancelRequest

pytestmark = pytest.mark.asyncio

V2 = API_PREFIX
NOW = datetime(2026, 10, 4, 9, 30, tzinfo=UTC)
SYDNEY = {"category": "dentist", "region": "-33.8688,151.2093", "radius_km": 5}


# Fakes shared with test_api_v2_leads.py


def search_row(**overrides: Any) -> SimpleNamespace:
    """A `searches` row as the readers return it."""
    values: dict[str, Any] = dict(
        id="srch_01", org_id="org_a", status="queued", stage="queued", origin="api",
        params={"radius_km": 5.0, "crawl": True, "verify": False, "only_verified": False, "icp": None},
        category_query="dentist", region_query="-33.8688,151.2093", lead_limit=None,
        created_by_user_id=None, api_key_id="key_rw", region_name=None, center_lat=None, center_lng=None,
        radius_km=None, bbox_west=None, bbox_south=None, bbox_east=None, bbox_north=None,
        found_count=None, lead_count=0, summary=None, credits_reserved=100, credits_claimed=0,
        credits_spent=None, credits_breakdown={"unit": 1}, error_code=None, error_message=None,
        created_at=NOW, started_at=None, finished_at=None,
    )  # fmt: skip
    return SimpleNamespace(**values | overrides)


class Auth:
    """Tokens and cookies to principals; a credential removed from the maps stops being valid."""

    def __init__(self, keys: dict[str, Principal], cookies: dict[str, Principal] | None = None):
        self.keys, self.cookies = dict(keys), dict(cookies or {})

    async def session(self, cookie_value: str) -> Principal | None:
        return self.cookies.get(cookie_value)

    async def api_key(self, token: str) -> Principal | None:
        return self.keys.get(token)


async def no_suggestions(query: str, limit: int) -> list[photon.Suggestion]:
    """The suggester of every test app: nothing here asks Photon."""
    return []


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def client_of(app: Any) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 4321))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN)


KEY_RW = Principal(kind="api_key", org_id="org_a", key_id="key_rw", scopes=frozenset({"read", "write"}))
KEY_RO = Principal(kind="api_key", org_id="org_a", key_id="key_ro", scopes=frozenset({"read"}))


class Fakes:
    """`create_app()` over fake sessions: the handlers run, the storage functions are replaced per test."""

    def __init__(self, **settings: Any):
        self.sent: list[tuple[str, str, Any]] = []
        self.announced: list[tuple[str, str, CancelRequest]] = []
        self.send_fails = False
        self.sessions = FakeSessions()
        self.idempotency = MemoryIdempotencyStore()
        self.resources = Resources(
            settings=make_settings(rl_enabled=False, **settings),
            sessions=self.sessions,
            authenticator=Auth({"pk_live_rw": KEY_RW, "pk_live_ro": KEY_RO}),
            idempotency=self.idempotency,
        )
        self.app = create_app(resources=self.resources)
        self.app.state.enqueue = self.enqueue
        self.app.dependency_overrides[seams.get_announce] = lambda: self.announce
        self.app.dependency_overrides[seams.get_suggester] = lambda: no_suggestions

    async def enqueue(self, queue: str, task_name: str, message: Any) -> None:
        if self.send_fails:
            raise ConnectionError("redis is down")
        # The transaction that wrote the task has ended by now.
        assert self.sessions.log[-1][1] == "commit"
        self.sent.append((queue, task_name, message))

    async def announce(self, org_id: str, search_id: str, request: CancelRequest) -> None:
        self.announced.append((org_id, search_id, request))

    def client(self) -> httpx.AsyncClient:
        return client_of(self.app)


@pytest.fixture
def fakes() -> Fakes:
    return Fakes(features="scoring,verification")


def stub_search_storage(monkeypatch: pytest.MonkeyPatch, rows: dict[str, SimpleNamespace]) -> None:
    """`search_reads` over a dict of rows keyed by id; another org's row reads as absent."""

    async def get(session, org_id, search_id):
        row = rows.get(search_id)
        return row if row is not None and row.org_id == org_id else None

    async def live(session, org_id, found):
        return {row.id: Live(message="Queued.") for row in found}

    async def yes(*args, **kwargs):
        return True

    async def settings_of(session, org_id):
        return {}

    async def none_active(session, org_id):
        return {"queued": sum(1 for row in rows.values() if row.status == "queued")}

    async def today(session, org_id):
        return len(rows)

    monkeypatch.setattr(search_reads, "get", get)
    monkeypatch.setattr(search_reads, "live", live)
    monkeypatch.setattr(search_reads, "lead_partition_ready", yes)
    monkeypatch.setattr(search_reads, "org_settings", settings_of)
    monkeypatch.setattr(search_reads, "active_counts", none_active)
    monkeypatch.setattr(search_reads, "submitted_today", today)


def stub_submit(monkeypatch: pytest.MonkeyPatch, rows: dict[str, SimpleNamespace], refuse: Exception | None = None):
    calls: list[dict[str, Any]] = []

    async def submit_search(session, org_id, params, origin="cli", *, budget=None, by=None, create_partitions=False):
        if refuse is not None:
            raise refuse
        search_id = f"srch_{len(rows) + 1:02d}"
        calls.append({"org_id": org_id, "params": params, "origin": origin, "budget": budget, "partitions": create_partitions})
        rows[search_id] = search_row(id=search_id, org_id=org_id)
        rows[search_id].by = by
        return TaskKey(org_id=org_id, search_id=search_id, stage=PLAN, queue="search")

    monkeypatch.setattr(searches_router, "submit_search", submit_search)
    return calls


# The access column, the rate classes and the (I) marks, against the reference

MY_GROUPS = ("Searches", "Leads", "Categories and regions", "Credits and usage")
MY_PREFIXES = ("/searches", "/leads", "/categories", "/regions", "/credits", "/usage", "/limits")
NOT_MINE = {("POST", "/leads/{}/draft")}  # under a lead's path, but an AI route: tests/test_api_v2_ai.py


def _template(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def reference_rows() -> dict[tuple[str, str], Endpoint]:
    """`(method, path)` -> the contract row, for the groups built here."""
    return {(endpoint.method, _template(endpoint.path)): endpoint for endpoint in ENDPOINTS if endpoint.group in MY_GROUPS}


def app_routes() -> dict[tuple[str, str], Any]:
    app = create_app(resources=Resources(settings=make_settings()))
    found = {}
    for route in iter_route_contexts(app.router.routes):
        full = route.path or ""
        path = full.removeprefix(V2)
        # Only the API's own routes: v1's removed paths at the root (`routers/legacy.py`) are not in the reference.
        if route.endpoint is None or not full.startswith(V2) or not path.startswith(MY_PREFIXES):
            continue
        for method in route.methods or ():
            if method != "HEAD" and (method, _template(path)) not in NOT_MINE:
                found[method, _template(path)] = route.endpoint
    return found


def access_rule(endpoint: Any):
    hints = typing.get_type_hints(endpoint, include_extras=True)
    for hint in hints.values():
        for extra in getattr(hint, "__metadata__", ()):
            if isinstance(extra, DependsParam) and access_of(extra.dependency) is not None:
                return access_of(extra.dependency)
    return None


async def test_every_endpoint_of_these_groups_exists_and_no_other() -> None:
    reference, built = reference_rows(), app_routes()
    assert len(reference) == 9 + 4 + 4 + 4
    assert set(built) == set(reference)


async def test_the_access_rule_of_each_route_is_the_reference_one() -> None:
    built = app_routes()
    for route, endpoint in reference_rows().items():
        rule = access_rule(built[route])
        assert rule is not None, route
        # Every route of these groups takes a session or a key: a member's role and a key's scope.
        assert endpoint.auth == "S·K" and endpoint.role == "member", route
        assert (rule.role, rule.scope) == (endpoint.role, endpoint.scope), route


def _rate_class(endpoint: Any, method: str) -> str:
    policy = getattr(endpoint, "__pk_route_policy__", DEFAULT_POLICY)
    return policy.rate_class or ("read" if method in SAFE_METHODS else "write")


async def test_idempotent_marks_and_rate_classes_follow_the_reference() -> None:
    built = app_routes()
    for (method, path), endpoint in reference_rows().items():
        policy = getattr(built[method, path], "__pk_route_policy__", DEFAULT_POLICY)
        assert policy.idempotent == endpoint.idempotent, (method, path)
    named = {
        ("POST", "/searches"): "search_submit",
        ("POST", "/searches/estimate"): "estimate",
        ("GET", "/regions/resolve"): "suggest",
        ("POST", "/leads/bulk"): "bulk",
        ("GET", "/searches/{}/export.csv"): "export",
        ("GET", "/categories"): "suggest",
        ("GET", "/categories/tree"): "suggest",
        ("GET", "/categories/{}"): "suggest",
    }
    for (method, path), endpoint in built.items():
        assert _rate_class(endpoint, method) == named.get((method, path), "read" if method == "GET" else "write")


async def test_scopes_are_enforced_over_http(fakes: Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_search_storage(monkeypatch, {})
    async with fakes.client() as client:
        anonymous = await client.get(f"{V2}/searches/srch_x")
        assert (anonymous.status_code, error_of(anonymous)["code"]) == (401, "unauthenticated")
        for method, path in (("POST", "/searches"), ("POST", "/searches/srch_x/cancel"), ("DELETE", "/searches/srch_x"),
                             ("DELETE", "/leads/lead_x"), ("POST", "/leads/bulk")):  # fmt: skip
            refused = await client.request(method, f"{V2}{path}", headers=bearer("pk_live_ro"), json={})
            assert (refused.status_code, error_of(refused)["code"]) == (403, "insufficient_scope"), path
            assert error_of(refused)["details"] == {"required": "write"}


# Parameters


def fields_of(call) -> dict[str, str]:
    with pytest.raises(ApiError) as refused:
        call()
    assert (refused.value.status, refused.value.code) == (422, "validation_failed")
    return refused.value.fields


async def test_cross_field_rules_name_the_field() -> None:
    check_params(SearchParams(**SYDNEY))
    assert "category" in fields_of(lambda: check_params(SearchParams(region="Sydney")))
    assert "radius_km" in fields_of(lambda: check_params(SearchParams(category="x", region="-33.8,151.2")))
    assert "icp" in fields_of(lambda: check_params(SearchParams(**SYDNEY, icp="clinics", crawl=False)))
    assert "sources" in fields_of(lambda: check_params(SearchParams(**SYDNEY, sources=["google_places"])))
    budgets = {"google_places": {"max_calls": 5}}
    assert "source_budgets" in fields_of(lambda: check_params(SearchParams(**SYDNEY, source_budgets=budgets)))
    assert "list_id" in fields_of(lambda: check_params(SearchParams(**SYDNEY, list_id="list_1")))
    check_params(SearchParams(**SYDNEY, sources=["overture"]))


async def test_unknown_request_fields_and_bad_values_are_422(fakes: Fakes) -> None:
    async with fakes.client() as client:
        extra = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY | {"colour": "red"})
        assert (extra.status_code, error_of(extra)["code"]) == (422, "validation_failed")
        assert "colour" in error_of(extra)["fields"]
        low = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY | {"min_confidence": 2})
        assert "min_confidence" in error_of(low)["fields"]
        malformed = await client.post(
            f"{V2}/searches", headers=bearer("pk_live_rw") | {"Content-Type": "application/json"}, content=b"{nope"
        )
        assert (malformed.status_code, error_of(malformed)["code"]) == (400, "bad_request")


@pytest.mark.parametrize(
    ("field", "value", "feature"),
    [("icp", "family clinics", "scoring"), ("verify", True, "verification"), ("only_verified", True, "verification"),
     ("find_emails", True, "email_finding"), ("browser", True, "browser_crawl")],
)  # fmt: skip
async def test_an_option_the_deployment_cannot_run_is_503(field: str, value: Any, feature: str) -> None:
    params = SearchParams(**SYDNEY, **{field: value})
    with pytest.raises(ApiError) as refused:
        check_features(params, make_settings())
    assert (refused.value.status, refused.value.code) == (503, "feature_unavailable")
    assert refused.value.details == {"feature": feature}
    check_features(params, make_settings(features=feature))


async def test_category_ids_are_checked_at_submit_with_suggestions() -> None:
    check_categories(["dental_clinic"])
    check_categories(None)
    with pytest.raises(ApiError) as refused:
        check_categories(["dental_clinik_zz"])
    assert (refused.value.status, refused.value.code) == (422, "unknown_category")
    assert isinstance(refused.value.details["suggestions"], list)


async def test_the_stages_get_the_fields_they_know_with_the_org_default() -> None:
    asked = stage_search(SearchParams(region="Austin", categories=["dental_clinic", "cafe"], name="Mine"), {})
    assert (asked.category, asked.include_personal) == ("dental_clinic,cafe", False)
    assert not hasattr(asked, "name")
    by_default = stage_search(SearchParams(**SYDNEY), {"include_personal_default": True})
    assert by_default.include_personal is True
    assert stage_search(SearchParams(**SYDNEY, include_personal=False), {"include_personal_default": True}).include_personal is False


# The Search object


async def test_a_queued_search_has_no_counters() -> None:
    search = search_of(search_row(), Live())
    assert (search.status, search.partial, search.progress.stage, search.progress.message) == ("queued", False, "queued", "Queued.")
    assert search.progress.leads is None and search.region is None and search.summary is None
    assert search.created_by.model_dump() == {"type": "api_key", "id": "key_rw"}
    assert search.credits.model_dump() == {"reserved": 100, "claimed": 0, "spent": None, "breakdown": None}
    assert search.params["category"] == "dentist" and "budget" not in search.params


@pytest.mark.parametrize(
    ("stage", "stages", "params", "expected"),
    [
        ("planning", {}, {}, "discovering"),
        ("discovering", {}, {}, "discovering"),
        ("processing", {"crawl": StageCount(total=5, open=2), "enrich": StageCount(total=3, open=3)}, {}, "crawling"),
        ("processing", {"crawl": StageCount(total=5), "merge": StageCount(total=5, open=1)}, {}, "crawling"),
        ("processing", {"crawl": StageCount(total=5), "enrich": StageCount(total=3, open=1)}, {}, "checking_emails"),
        ("processing", {"enrich": StageCount(total=3, open=1)}, {"verify": True}, "verifying"),
        ("processing", {"enrich": StageCount(total=3), "score": StageCount(total=3, open=2)}, {"icp": "x"}, "scoring"),
        ("processing", {"crawl": StageCount(total=5)}, {}, "finishing"),
        ("finalizing", {}, {}, "finishing"),
    ],
)
async def test_a_running_search_reports_the_v1_stage_names(stage, stages, params, expected) -> None:
    row = search_row(status="running", stage=stage, params=params, found_count=9)
    assert progress_of(row, Live(stages=stages, leads=LeadCounts())).stage == expected


async def test_a_running_search_counts_from_tasks_and_lead_flags() -> None:
    row = search_row(status="running", stage="processing", found_count=949, params={"verify": True, "icp": "x"})
    live = Live(
        message="Crawling 735 websites (12 already cached)...",
        crawl_cached=12,
        stages={"crawl": StageCount(total=735, open=525), "enrich": StageCount(total=90, open=30)},
        leads=LeadCounts(leads=735, with_website=735, with_email=96, with_phone=701),
    )
    progress = progress_of(row, live).model_dump()
    assert progress == {
        "stage": "crawling", "message": "Crawling 735 websites (12 already cached)...", "discovered": 949,
        "leads": 735, "with_website": 735, "with_email": 96, "with_phone": 701,
        "crawl_total": 735, "crawl_done": 210, "crawl_cached": 12,
        "verify_total": 90, "verify_done": 60, "score_total": None, "score_done": None,
    }  # fmt: skip
    # Until discovery has stored leads, `leads` is null: the cue that the lead endpoints would answer 409.
    assert progress_of(search_row(status="running", stage="discovering"), live).leads is None
    # Verification that was not asked for has no counters, whatever tasks exist.
    assert progress_of(search_row(status="running", stage="processing", found_count=1), live).verify_total is None


async def test_an_ended_search_reads_its_counters_from_the_summary() -> None:
    summary = {"with_website": 3, "with_email": 2, "with_phone": 3, "crawl_statuses": {"ok": 1, "error": 1},
               "verified": 2, "verified_cached": 1, "verify_failed": 0, "scored": 3}  # fmt: skip
    lines = [{"metric": "lead", "units": 3, "unit_cost": 1, "credits": 3}]
    row = search_row(
        status="partial", stage="done", found_count=4, lead_count=3, summary=summary, error_code="deadline",
        credits_reserved=3, credits_claimed=3, credits_spent=3, credits_breakdown={"unit": 1, "lines": lines},
        params={"only_verified": True, "name": "Austin dentists"}, region_name="Austin", center_lat=30.27,
        center_lng=-97.74, bbox_west=-97.94, bbox_south=30.1, bbox_east=-97.56, bbox_north=30.52,
        created_by_user_id="usr_1", api_key_id=None,
    )  # fmt: skip
    search = search_of(row, Live(message="Done."))
    assert (search.status, search.partial, search.name, search.error_code) == ("partial", True, "Austin dentists", "deadline")
    progress = search.progress
    assert (progress.stage, progress.leads, progress.crawl_total, progress.crawl_done) == ("done", 3, 2, 2)
    assert (progress.verify_total, progress.verify_done, progress.score_total) == (3, 3, None)
    assert search.region.bbox == [-97.94, 30.1, -97.56, 30.52] and search.region.radius_km is None
    assert search.credits.spent == 3 and search.credits.breakdown[0].model_dump() == lines[0]
    assert search.created_by.model_dump() == {"type": "user", "id": "usr_1"}
    assert progress_of(search_row(status="failed", stage="done"), None).stage == "failed"
    assert progress_of(search_row(status="cancelled", stage="done"), None).stage == "cancelled"


async def test_suggestions_are_read_out_of_the_stored_sentence() -> None:
    message = "No category matches 'dentst'. Did you mean: dentist, dental_clinic?"
    failed = search_row(status="failed", error_code="unknown_category", error_message=message)
    assert suggestions_of(failed) == ["dentist", "dental_clinic"]
    assert search_of(failed).suggestions == ["dentist", "dental_clinic"] and search_of(failed).error == message
    assert suggestions_of(search_row(status="failed", error_code="region_not_found", error_message=message)) == []


# The read queries compile for Postgres


def sql_of(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


class Recording:
    """A session that keeps the statements it is given and answers with nothing."""

    def __init__(self) -> None:
        self.statements: list[Any] = []

    async def execute(self, statement: Any, parameters: Any = None):
        self.statements.append(statement)
        return _Nothing()


class _Nothing:
    def all(self):
        return []

    def __iter__(self):
        return iter(())

    def scalar_one(self):
        return 0

    def scalar_one_or_none(self):
        return None

    def one_or_none(self):
        return None

    def first(self):
        return None

    def scalars(self):
        return self


async def test_search_queries_always_name_the_org() -> None:
    session = Recording()
    wanted = SearchFilter(statuses=("running", "done"), created_by="usr_1", q="50%_off")
    await search_reads.get(session, "org_a", "srch_1")
    await search_reads.page(session, "org_a", wanted, before=(NOW, "srch_1"), limit=21)
    await search_reads.count(session, "org_a", wanted)
    await search_reads.live(session, "org_a", [search_row(status="running")])
    await search_reads.active_counts(session, "org_a")
    await search_reads.submitted_today(session, "org_a")
    await credit_reads.ledger_page(session, "org_a", credit_reads.LedgerFilter(kind="settle", search_id="srch_1"), before=9, limit=51)
    await credit_reads.usage(session, "org_a", first=date(2026, 1, 1), last=date(2026, 2, 1), metrics=["leads"], group_by=["month", "source"])
    assert len(session.statements) == 11
    for statement in session.statements:
        assert "org_id = " in sql_of(statement), sql_of(statement)
    # The four counters of an open search: message, cached sites, tasks by stage, lead flags pruned by id.
    assert "leads.id >=" in sql_of(session.statements[6]) and "leads.id <" in sql_of(session.statements[6])
    assert search_reads.like("50%_off") == "%50\\%\\_off%"


# Submit, over fakes


async def test_submit_answers_202_with_the_search_and_sends_after_the_commit(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    calls = stub_submit(monkeypatch, rows)
    body = SYDNEY | {"name": "Sydney dentists", "categories": ["dental_clinic"], "budget": 50, "limit": 40}
    async with fakes.client() as client:
        answer = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=body)
    assert answer.status_code == 202, answer.text
    assert answer.headers["Location"] == f"{V2}/searches/srch_01"
    search = answer.json()
    assert (search["id"], search["status"], search["progress"]["stage"]) == ("srch_01", "queued", "queued")
    assert [(queue, name, message.search_id, message.stage) for queue, name, message in fakes.sent] == [
        ("search", "search.run", "srch_01", "plan")
    ]
    assert calls[0]["origin"] == "api" and calls[0]["budget"] == 50 and calls[0]["params"].limit == 40
    # The creator, the key and the request's own fields go in with the row: one write, not two.
    by = rows["srch_01"].by
    assert (by.api_key_id, by.user_id, by.idempotency_key) == ("key_rw", None, None)
    assert by.extra == {"name": "Sydney dentists", "categories": ["dental_clinic"], "find_emails": False}
    # The API's role owns no table: it checks the month's partition and never creates it.
    assert calls[0]["partitions"] is False
    # One transaction, scoped to the org before anything else, committed before the send.
    assert [entry for _, entry in fakes.sessions.log][:2] == ["begin", "execute {'org_id': 'org_a'}"]
    assert fakes.sessions.opened == 1


async def test_submit_twice_with_one_key_creates_one_search(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    calls = stub_submit(monkeypatch, rows)
    headers = bearer("pk_live_rw") | {"Idempotency-Key": "once"}
    async with fakes.client() as client:
        first = await client.post(f"{V2}/searches", headers=headers, json=SYDNEY)
        again = await client.post(f"{V2}/searches", headers=headers, json=SYDNEY)
        other = await client.post(f"{V2}/searches", headers=headers, json=SYDNEY | {"limit": 3})
    assert (first.status_code, again.status_code) == (202, 202)
    assert again.json() == first.json() and again.headers["Idempotent-Replayed"] == "true"
    assert len(calls) == 1 and len(fakes.sent) == 1 and len(rows) == 1
    assert rows["srch_01"].by.idempotency_key == "once"
    assert (other.status_code, error_of(other)["code"]) == (422, "idempotency_key_reuse")


async def test_ten_concurrent_submits_with_one_key_run_the_handler_once(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    calls = stub_submit(monkeypatch, rows)
    headers = bearer("pk_live_rw") | {"Idempotency-Key": "race"}
    async with fakes.client() as client:
        answers = await asyncio.gather(*(client.post(f"{V2}/searches", headers=headers, json=SYDNEY) for _ in range(10)))
    assert {answer.status_code for answer in answers} <= {202, 409}
    assert len(calls) == 1 and len(fakes.sent) == 1
    for answer in answers:
        if answer.status_code == 409:
            assert error_of(answer)["code"] == "idempotency_in_progress"
        else:
            assert answer.json()["id"] == "srch_01"


async def test_no_credits_is_402_with_the_balance_and_nothing_is_sent(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    stub_submit(monkeypatch, rows, refuse=credits.InsufficientCredits(1, 2))
    async with fakes.client() as client:
        answer = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)
    error = error_of(answer)
    assert (answer.status_code, error["code"], error["details"]) == (402, "insufficient_credits", {"balance": 1, "needed": 2})
    assert fakes.sent == [] and fakes.sessions.log[-1][1] == "rollback"


async def test_a_budget_below_one_lead_is_422(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    stub_submit(monkeypatch, rows, refuse=credits.BudgetTooSmall(1, 2))
    async with fakes.client() as client:
        answer = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY | {"budget": 1})
    assert (answer.status_code, error_of(answer)["code"]) == (422, "budget_too_small")
    assert error_of(answer)["fields"] == {"budget": "must be at least 2"}


async def test_a_lost_send_still_answers_202(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    stub_submit(monkeypatch, rows)
    fakes.send_fails = True
    async with fakes.client() as client:
        answer = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)
    # The row and its plan task are committed; the scheduler's orphan sweep sends the message.
    assert answer.status_code == 202 and "srch_01" in rows and fakes.sessions.log[-1][1] == "commit"


async def test_a_missing_partition_is_503_and_no_ddl_is_tried(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    calls = stub_submit(monkeypatch, rows)

    async def missing(session):
        return False

    monkeypatch.setattr(search_reads, "lead_partition_ready", missing)
    async with fakes.client() as client:
        answer = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)
    assert (answer.status_code, error_of(answer)["code"]) == (503, "unavailable")
    assert calls == [] and fakes.sent == []


async def test_queue_and_daily_quotas_are_429(fakes: Fakes, monkeypatch) -> None:
    rows: dict[str, SimpleNamespace] = {}
    stub_search_storage(monkeypatch, rows)
    stub_submit(monkeypatch, rows)
    fakes.app.dependency_overrides[get_quotas] = lambda: SearchQuotas(max_queued_searches=1, searches_per_day=500)
    async with fakes.client() as client:
        assert (await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)).status_code == 202
        full = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)
        assert (full.status_code, error_of(full)["code"]) == (429, "quota_exceeded")
        fakes.app.dependency_overrides[get_quotas] = lambda: SearchQuotas(max_queued_searches=50, searches_per_day=2)
        daily = await client.post(f"{V2}/searches", headers=bearer("pk_live_rw"), json=SYDNEY)
        assert (daily.status_code, error_of(daily)["code"]) == (429, "quota_exceeded")
        assert int(daily.headers["Retry-After"]) >= 1
    assert len(fakes.sent) == 1


# Get, cancel, delete over fakes


async def test_get_is_404_for_a_missing_search_and_for_another_orgs(fakes: Fakes, monkeypatch) -> None:
    stub_search_storage(monkeypatch, {"srch_b": search_row(id="srch_b", org_id="org_b"), "srch_a": search_row(id="srch_a")})
    async with fakes.client() as client:
        assert (await client.get(f"{V2}/searches/srch_a", headers=bearer("pk_live_ro"))).json()["id"] == "srch_a"
        for search_id in ("srch_b", "srch_none"):
            for path in ("", "/leads", "/events", "/export.csv"):
                answer = await client.get(f"{V2}/searches/{search_id}{path}", headers=bearer("pk_live_ro"))
                assert (answer.status_code, error_of(answer)["code"]) == (404, "not_found"), path
            cancelled = await client.post(f"{V2}/searches/{search_id}/cancel", headers=bearer("pk_live_rw"))
            assert cancelled.status_code == 404


async def test_cancel_queued_running_and_ended(fakes: Fakes, monkeypatch) -> None:
    rows = {"srch_q": search_row(id="srch_q"), "srch_r": search_row(id="srch_r", status="running", stage="processing"),
            "srch_d": search_row(id="srch_d", status="done", stage="done")}  # fmt: skip
    stub_search_storage(monkeypatch, rows)
    kept: list[bool] = []

    async def request_cancel(session, org_id, search_id, *, keep_results=True):
        kept.append(keep_results)
        row = rows[search_id]
        if row.status not in ("queued", "running"):
            return CancelRequest()
        was, row.status = row.status, "cancelled" if row.status == "queued" else "cancelling"
        return CancelRequest(was=was, keep_results=keep_results)

    monkeypatch.setattr(searches_router, "request_cancel", request_cancel)
    async with fakes.client() as client:
        queued = await client.post(f"{V2}/searches/srch_q/cancel", headers=bearer("pk_live_rw"))
        running = await client.post(f"{V2}/searches/srch_r/cancel", headers=bearer("pk_live_rw"), json={"keep_results": False})
        ended = await client.post(f"{V2}/searches/srch_d/cancel", headers=bearer("pk_live_rw"), json={})
        twice = await client.post(f"{V2}/searches/srch_r/cancel", headers=bearer("pk_live_rw"))
    assert (queued.status_code, queued.json()["status"]) == (202, "cancelled")
    assert (running.status_code, running.json()["status"]) == (202, "cancelling")
    assert kept == [True, False, True, True]
    for refused in (ended, twice):
        assert (refused.status_code, error_of(refused)["code"]) == (409, "search_not_cancellable")
    # Both are announced; `announce_cancel` itself tells only the tasks of the one that was running.
    assert [(search_id, request.notify) for _, search_id, request in fakes.announced] == [("srch_q", False), ("srch_r", True)]


async def test_delete_is_204_409_while_active_and_404(fakes: Fakes, monkeypatch) -> None:
    outcomes = {"srch_done": "deleted", "srch_running": "active"}

    async def delete(session, org_id, search_id):
        return outcomes.get(search_id)

    monkeypatch.setattr(search_edits, "delete", delete)
    async with fakes.client() as client:
        gone = await client.delete(f"{V2}/searches/srch_done", headers=bearer("pk_live_rw"))
        active = await client.delete(f"{V2}/searches/srch_running", headers=bearer("pk_live_rw"))
        missing = await client.delete(f"{V2}/searches/srch_x", headers=bearer("pk_live_rw"))
    assert (gone.status_code, gone.content) == (204, b"")
    assert (active.status_code, error_of(active)["code"]) == (409, "conflict")
    assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")


async def test_leads_of_a_search_that_has_stored_none_yet_is_409(fakes: Fakes, monkeypatch) -> None:
    stub_search_storage(monkeypatch, {"srch_q": search_row(id="srch_q"), "srch_r": search_row(id="srch_r", status="running")})
    async with fakes.client() as client:
        for search_id, status in (("srch_q", "queued"), ("srch_r", "running")):
            leads = await client.get(f"{V2}/searches/{search_id}/leads", headers=bearer("pk_live_ro"))
            assert (leads.status_code, error_of(leads)["code"]) == (409, "search_not_ready")
            assert error_of(leads)["details"] == {"status": status}
            export = await client.get(f"{V2}/searches/{search_id}/export.csv", headers=bearer("pk_live_ro"))
            assert (export.status_code, error_of(export)["code"]) == (409, "search_not_ready")


# The event stream over HTTP

FAST = StreamTimings(keepalive_s=5, repoll_s=0.05, fallback_poll_s=0.02, recheck_s=0.05, max_s=5, progress_min_s=0.01)


def stored(seq: int, type_: str = "stage.progress") -> dict[str, Any]:
    return {"seq": seq, "type": type_, "stage": "crawl", "at": NOW.isoformat(), "data": {}, "message": f"event {seq}"}


class Feed:
    """A search's stored events, in memory; `ended` is its final body once it has one."""

    def __init__(self, events: list[dict[str, Any]]):
        self.events, self.ended, self.valid = events, None, True

    async def events_after(self, seq: int):
        await asyncio.sleep(0)
        return [event for event in self.events if event["seq"] > seq]

    async def progress(self):
        return {"stage": "crawling", "credits": {"reserved": 5, "claimed": 1}}

    async def final(self):
        return self.ended

    async def allowed(self):
        return self.valid


def parse(body: str) -> list[tuple[str, int | None, Any]]:
    """`(event, id, data)` per frame; comments and retry hints are left out."""
    frames = []
    for block in body.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line and not line.startswith(":"))
        if "event" in lines:
            frames.append((lines["event"], int(lines["id"]) if "id" in lines else None, json.loads(lines["data"])))
    return frames


def streaming(fakes: Fakes, monkeypatch, feed: Feed, channel: MemoryChannel | None = None) -> None:
    stub_search_storage(monkeypatch, {"srch_01": search_row(status="running")})
    monkeypatch.setattr(searches_router, "_feed", lambda *args: feed)
    fakes.app.dependency_overrides[seams.get_stream_timings] = lambda: FAST
    if channel is not None:
        fakes.app.dependency_overrides[seams.get_subscribe] = lambda: channel


async def test_stream_replays_after_last_event_id_then_follows_then_ends(fakes: Fakes, monkeypatch) -> None:
    feed, channel = Feed([stored(seq) for seq in range(1, 8)]), MemoryChannel()
    streaming(fakes, monkeypatch, feed, channel)

    async def worker() -> None:
        while not channel.listeners("srch_01"):
            await asyncio.sleep(0.005)
        for seq in range(8, 12):
            # Committed, then published: the stream may meet either first.
            feed.events.append(stored(seq))
            await channel.publish("srch_01", stored(seq))
            await channel.publish("srch_01", {"type": "tick"})
            await asyncio.sleep(0.005)
        feed.events.append(stored(12, "search.finished"))
        feed.ended = {"id": "srch_01", "status": "done"}
        await channel.publish("srch_01", stored(12, "search.finished"))

    async with fakes.client() as client:
        working = asyncio.create_task(worker())
        answer = await client.get(f"{V2}/searches/srch_01/events", headers=bearer("pk_live_ro") | {"Last-Event-ID": "5"})
        await working
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/event-stream")
    assert answer.headers["Cache-Control"] == "no-cache, no-transform" and answer.headers["X-Accel-Buffering"] == "no"
    frames = parse(answer.text)
    # Nothing at or before the resume point, nothing lost, nothing twice, in order.
    assert [seq for event, seq, _ in frames if event == "status"] == list(range(6, 13))
    assert frames[-1] == ("end", None, {"id": "srch_01", "status": "done"})
    snapshot = next(data for event, _, data in frames if event == "progress")
    assert snapshot["credits"] == {"reserved": 5, "claimed": 1}
    assert fakes.app.state.pk_open_streams.total == 0


async def test_the_after_parameter_wins_and_a_stream_without_redis_polls(fakes: Fakes, monkeypatch) -> None:
    feed = Feed([stored(seq) for seq in range(1, 4)])
    feed.ended = {"id": "srch_01", "status": "done"}
    streaming(fakes, monkeypatch, feed)
    async with fakes.client() as client:
        answer = await client.get(f"{V2}/searches/srch_01/events?after=2", headers=bearer("pk_live_ro") | {"Last-Event-ID": "0"})
    assert [seq for event, seq, _ in parse(answer.text) if event == "status"] == [3]


async def test_a_revoked_key_closes_the_stream_with_an_error_event(fakes: Fakes, monkeypatch) -> None:
    feed = Feed([stored(1)])
    streaming(fakes, monkeypatch, feed, MemoryChannel())
    feed.valid = False
    async with fakes.client() as client:
        answer = await client.get(f"{V2}/searches/srch_01/events", headers=bearer("pk_live_ro"))
    assert parse(answer.text)[-1] == ("error", None, {"code": "unauthenticated"})


async def test_the_stream_rechecks_the_credential_it_was_opened_with(fakes: Fakes) -> None:
    request = SimpleNamespace(headers={"authorization": "Bearer pk_live_ro"})
    allowed = searches_router._still_valid(request, fakes.resources, KEY_RO)
    assert await allowed() is True
    moved = Principal(kind="api_key", org_id="org_b", key_id="key_ro", scopes=frozenset({"read"}))
    fakes.resources.authenticator.keys["pk_live_ro"] = moved
    assert await allowed() is False
    del fakes.resources.authenticator.keys["pk_live_ro"]
    assert await allowed() is False


async def test_open_streams_are_capped_per_caller_and_released() -> None:
    streams, holders = OpenStreams(maximum=100), holders_of(KEY_RO)
    assert holders == [("key:key_ro", 10), ("org:org_a", 30)]
    user = Principal(kind="user", org_id="org_a", user_id="usr_1", role="member", session_id="s")
    for _ in range(PER_USER):
        streams.take(holders_of(user))
    with pytest.raises(ApiError) as refused:
        streams.take(holders_of(user))
    assert (refused.value.status, refused.value.code) == (429, "rate_limited")
    # A refusal counts against nobody, and another caller of the org still gets in.
    assert streams.total == PER_USER
    streams.take(holders)
    streams.give_back(holders_of(user))
    streams.take(holders_of(user))
    full = OpenStreams(maximum=1)
    full.take(holders)
    with pytest.raises(ApiError):
        full.take(holders_of(user))


# Categories and regions


async def test_category_search_orders_alias_exact_prefix_fuzzy(fakes: Fakes) -> None:
    async with fakes.client() as client:
        answer = await client.get(f"{V2}/categories?q=dental clinic&limit=5", headers=bearer("pk_live_ro"))
        assert answer.status_code == 200 and answer.headers["Cache-Control"] == "private, max-age=300"
        first = answer.json()["data"][0]
        assert (first["id"], first["match"], first["approx_count"]) == ("dental_clinic", "exact", None)
        assert first["path"][-1] == "dental_clinic" and first["parent_id"] == first["path"][-2]
        assert "overture" in first["sources"] and len(answer.json()["data"]) <= 5
        prefix = (await client.get(f"{V2}/categories?q=dent", headers=bearer("pk_live_ro"))).json()["data"]
        assert prefix and all(match["match"] in ("prefix", "fuzzy", "alias") for match in prefix)
        fuzzy = (await client.get(f"{V2}/categories?q=dentl clnic", headers=bearer("pk_live_ro"))).json()["data"]
        assert all(match["match"] == "fuzzy" for match in fuzzy)
        for bad in ("", "?q=", "?q=x&limit=51", "?q=x&lat=1"):
            refused = await client.get(f"{V2}/categories{bad}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, error_of(refused)["code"]) == (422, "validation_failed"), bad


async def test_category_tree_and_one_category(fakes: Fakes) -> None:
    async with fakes.client() as client:
        top = (await client.get(f"{V2}/categories/tree", headers=bearer("pk_live_ro"))).json()["data"]
        assert top and all(node["parent_id"] is None and node["path"] == [node["id"]] for node in top)
        assert [node["label"].lower() for node in top] == sorted(node["label"].lower() for node in top)
        parent = next(node for node in top if node["child_count"])
        children = (await client.get(f"{V2}/categories/tree?parent={parent['id']}", headers=bearer("pk_live_ro"))).json()["data"]
        assert len(children) == parent["child_count"] and all(node["parent_id"] == parent["id"] for node in children)
        one = await client.get(f"{V2}/categories/{parent['id']}", headers=bearer("pk_live_ro"))
        assert one.json() == {name: parent[name] for name in ("id", "label", "parent_id", "path", "aliases", "sources")}
        for missing in ("/categories/no_such_thing", "/categories/tree?parent=no_such_thing"):
            refused = await client.get(f"{V2}{missing}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, error_of(refused)["code"]) == (404, "not_found")
    assert categories_router.index() is categories_router.index()


# Estimates

AUSTIN = Region(name="Austin, Texas", lat=30.27, lng=-97.74, bbox=BBox(west=-97.94, south=30.1, east=-97.56, north=30.52))


async def test_the_estimate_from_a_count_a_balance_and_the_costs() -> None:
    counted = seams.PlaceCount(total=949, points=[[-97.7, 30.4]])
    params = SearchParams(category="dentist", region="Austin", icp="family practices")
    found = estimates.build(params, AUSTIN, [], counted, 500, credits.Costs())
    assert found.candidates.model_dump() == {"total": 949, "by_source": {"overture": 949}, "exact": True, "points": [[-97.7, 30.4]]}
    assert found.cost.model_dump() == {
        "unit": 2, "max": 1898,
        "breakdown": [{"metric": "lead", "unit_cost": 1}, {"metric": "scored_lead", "unit_cost": 1}],
    }  # fmt: skip
    assert (found.balance, found.affordable_leads, found.warnings) == (500, 250, ["Balance covers 250 of up to 949 leads."])
    assert found.expected_leads.high == 949 and found.expected_leads.low <= 949
    assert found.region.bbox == [-97.94, 30.1, -97.56, 30.52]
    limited = estimates.build(SearchParams(category="x", region="Austin", limit=100, verify=True), AUSTIN, [], counted, 500, credits.Costs())
    assert (limited.cost.max, limited.expected_leads.high, limited.warnings) == (200, 100, [])


async def test_an_estimate_prices_finding_as_the_reservation_does() -> None:
    costs = credits.Costs(per_lead=1, per_verified_email=2, per_found_email=3)
    asked = SearchParams(category="x", region="Austin", limit=10, verify=True, find_emails=True)
    found = estimates.build(asked, AUSTIN, [], None, 1000, costs)
    assert [line.metric for line in found.cost.breakdown] == ["lead", "verified_email", "found_email"]
    assert found.cost.unit == costs.unit(verifying=True, finding=True) == 6


async def test_an_estimate_with_no_local_data_has_no_candidates() -> None:
    found = estimates.build(SearchParams(category="x", region="Austin"), AUSTIN, [], None, 0, credits.Costs())
    assert found.candidates is None and found.expected_leads is None and found.cost.max is None
    assert found.warnings == [estimates.NO_COUNT, "The balance does not cover one lead of this search."]


async def test_place_counts_never_download(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("PROSPEKTOR_OVERTURE_RELEASE", raising=False)
    counts = seams.PlaceCounts(tmp_path)
    assert await counts.count(AUSTIN.bbox, ["dental_clinic"], 0.6) is None
    # A known release with no extract for this area is still no count, and no fetch.
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", "2026-09-23.1")
    assert await counts.count(AUSTIN.bbox, ["dental_clinic"], 0.6) is None


async def test_place_counts_read_the_region_file_a_search_left(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)
    rows = [
        overture_row("a", "Smile Dental", lng=-97.74, lat=30.27),
        overture_row("b", "Bright Teeth", lng=-97.70, lat=30.30),
        overture_row("c", "Corner Cafe", lng=-97.72, lat=30.28, basic_category="cafe", category="cafe", hierarchy=["food_and_drink", "cafe"]),
    ]
    write_region_file(tmp_path, AUSTIN.bbox, rows)
    counted = await seams.PlaceCounts(tmp_path).count(AUSTIN.bbox, ["dental_clinic"], 0.6)
    assert counted is not None and counted.total == 2 and len(counted.points) == 2


async def test_estimate_error_codes_over_http(fakes: Fakes, monkeypatch) -> None:
    async def nowhere(query: str) -> Place:
        raise RegionNotFound(f"Could not find region: {query!r}")

    async def no_cache(session, query, geocoder):
        return (await geocoder(query)).model_dump(mode="json")

    monkeypatch.setattr(estimates, "resolve_place", no_cache)
    fakes.app.dependency_overrides[seams.get_geocoder] = lambda: nowhere
    async with fakes.client() as client:
        unknown = await client.post(f"{V2}/searches/estimate", headers=bearer("pk_live_ro"), json=SYDNEY | {"category": "zeppelin hangar"})
        assert (unknown.status_code, error_of(unknown)["code"]) == (422, "unknown_category")
        assert "suggestions" in error_of(unknown)["details"]
        lost = await client.post(f"{V2}/searches/estimate", headers=bearer("pk_live_ro"), json={"category": "dentist", "region": "Atlantis"})
        assert (lost.status_code, error_of(lost)["code"]) == (422, "region_not_found")
        shapeless = await client.post(f"{V2}/searches/estimate", headers=bearer("pk_live_ro"), json={"region": "Austin"})
        assert error_of(shapeless)["fields"].keys() == {"category"}


DELHIS = [
    photon.Suggestion(name="Delhi, India", lat=28.65, lng=77.22, bbox=BBox(west=76.84, south=28.4, east=77.35, north=28.88), country="IN", kind="state"),
    photon.Suggestion(name="Delhi, Delaware, Iowa, United States", lat=42.43, lng=-91.33, bbox=BBox(west=-91.34, south=42.42, east=-91.32, north=42.44), country="US", kind="city"),
]  # fmt: skip


async def test_a_name_being_typed_gets_every_place_it_may_mean(fakes: Fakes, monkeypatch) -> None:
    asked: list[tuple[str, int]] = []
    kept: list[str] = []

    async def suggest(query: str, limit: int) -> list[photon.Suggestion]:
        asked.append((query, limit))
        return DELHIS

    async def remember(session, places) -> None:
        kept.extend(place.name for place in places)

    async def unused(query: str) -> Place:
        raise AssertionError("the geocoder is not asked when there are suggestions")

    monkeypatch.setattr(categories_router, "remember_places", remember)
    fakes.app.dependency_overrides[seams.get_suggester] = lambda: suggest
    fakes.app.dependency_overrides[seams.get_geocoder] = lambda: unused
    async with fakes.client() as client:
        found = await client.get(f"{V2}/regions/resolve?q=delh&limit=3", headers=bearer("pk_live_ro"))

    assert found.status_code == 200, found.text
    assert asked == [("delh", 3)] and kept == [place.name for place in DELHIS]
    assert found.json()["data"] == [
        {"name": "Delhi, India", "lat": 28.65, "lng": 77.22, "bbox": [76.84, 28.4, 77.35, 28.88], "country": "IN", "kind": "state"},
        {"name": "Delhi, Delaware, Iowa, United States", "lat": 42.43, "lng": -91.33, "bbox": [-91.34, 42.42, -91.32, 42.44], "country": "US", "kind": "city"},
    ]  # fmt: skip


async def test_without_suggestions_the_geocoder_answers_and_coordinates_never_ask_for_any(fakes: Fakes, monkeypatch) -> None:
    asked: list[str] = []

    async def suggest(query: str, limit: int) -> list[photon.Suggestion]:
        asked.append(query)
        return []

    async def geocoder(query: str) -> Place:
        return Place(name=f"Found {query}", lat=1.0, lng=2.0, bbox=AUSTIN.bbox)

    async def no_cache(session, query, geocoder):
        return (await geocoder(query)).model_dump(mode="json")

    monkeypatch.setattr(categories_router, "resolve_place", no_cache)
    fakes.app.dependency_overrides[seams.get_suggester] = lambda: suggest
    fakes.app.dependency_overrides[seams.get_geocoder] = lambda: geocoder
    async with fakes.client() as client:
        named = await client.get(f"{V2}/regions/resolve?q=Austin", headers=bearer("pk_live_ro"))
        point = await client.get(f"{V2}/regions/resolve?q=30.27,-97.74", headers=bearer("pk_live_ro"))

    assert [place["name"] for place in named.json()["data"]] == ["Found Austin"]
    assert point.status_code == 200 and asked == ["Austin"]


async def test_the_suggester_gives_nothing_when_photon_is_down_or_over_its_rate(monkeypatch) -> None:
    resources = Resources(settings=make_settings(), limiter=MemoryRateLimiter())
    ask = seams.get_suggester(resources)
    calls: list[str] = []

    def down(query: str, limit: int) -> list[photon.Suggestion]:
        calls.append(query)
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(photon, "search", down)
    assert await ask("delh", 5) == []

    monkeypatch.setattr(photon, "search", lambda query, limit: calls.append(query) or DELHIS)
    assert await ask("delh", 5) == DELHIS
    # Past the burst the fleet's bucket is empty: no request is made, and the caller falls back.
    answers = [await ask("delh", 5) for _ in range(seams.SUGGEST_RATE.burst + 2)]
    assert answers[-1] == [] and len(calls) <= seams.SUGGEST_RATE.burst + 2


async def test_the_geocoder_is_asked_at_most_once_a_second() -> None:
    resources = Resources(settings=make_settings(), limiter=MemoryRateLimiter())
    ask = seams.get_geocoder(resources)
    asked: list[str] = []

    def lookup(query: str) -> dict:
        asked.append(query)
        return {"name": "Austin", "lat": 30.27, "lng": -97.74, "bbox": {"west": -98, "south": 30, "east": -97, "north": 31}}

    import prospektor.discovery.geocode as geocode

    original, geocode.lookup = geocode.lookup, lookup
    try:
        assert (await ask("Austin")).name == "Austin"
        with pytest.raises(ApiError) as refused:
            await ask("Dallas")
    finally:
        geocode.lookup = original
    assert (refused.value.status, refused.value.code, asked) == (503, "busy", ["Austin"])
    assert "Retry-After" in refused.value.headers


# Usage and limits: what needs no database


async def test_usage_parameters_are_validated(fakes: Fakes) -> None:
    async with fakes.client() as client:
        for query, field in (
            ("from=2026-01-01&to=2027-06-01", "to"),
            ("from=2026-02-01&to=2026-01-01", "to"),
            ("from=2026-01-01&to=2026-01-02&group_by=colour", "group_by"),
            ("to=2026-01-02", "from"),
        ):
            refused = await client.get(f"{V2}/usage?{query}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, error_of(refused)["code"]) == (422, "validation_failed"), query
            assert field in error_of(refused)["fields"]
        bad_limit = await client.get(f"{V2}/credits/ledger?limit=501", headers=bearer("pk_live_ro"))
        assert bad_limit.status_code == 422
        forged = await client.get(f"{V2}/credits/ledger?cursor=abc.def", headers=bearer("pk_live_ro"))
        assert "cursor" in error_of(forged)["fields"]
        unknown = await client.get(f"{V2}/searches?status=sleeping", headers=bearer("pk_live_ro"))
        assert "status" in error_of(unknown)["fields"]


# From here on: a real Postgres, as the `prospektor_api` role. Skipped without PROSPEKTOR_TEST_DATABASE_URL.

GRANTED = 1000


class Tenant:
    """One org with a user, a read-write key and a read-only key, all as rows the foreign keys accept."""

    def __init__(self, name: str):
        self.org_id = ids.new_id("org")
        self.user_id = ids.new_id("usr")
        self.key_id, self.reader_id = ids.new_id("key"), ids.new_id("key")
        self.token, self.reader_token = f"pk_live_{name}_{secrets.token_hex(6)}", f"pk_live_{name}r_{secrets.token_hex(6)}"
        self.cookie = f"cookie-{secrets.token_hex(6)}"
        self.name = name

    def rows(self) -> list[Any]:
        return [
            models.Org(id=self.org_id, name=self.name),
            models.User(id=self.user_id, email=f"{secrets.token_hex(6)}@example.test", password_hash="x"),
            models.ApiKey(id=self.key_id, org_id=self.org_id, hash=secrets.token_hex(32), hint="rw"),
            models.ApiKey(id=self.reader_id, org_id=self.org_id, hash=secrets.token_hex(32), hint="ro"),
        ]

    @property
    def key(self) -> Principal:
        return Principal(kind="api_key", org_id=self.org_id, key_id=self.key_id, scopes=frozenset({"read", "write"}))

    @property
    def reader(self) -> Principal:
        return Principal(kind="api_key", org_id=self.org_id, key_id=self.reader_id, scopes=frozenset({"read"}))

    @property
    def member(self) -> Principal:
        return Principal(kind="user", org_id=self.org_id, user_id=self.user_id, role="member", session_id="sess_" + self.name)

    @property
    def headers(self) -> dict[str, str]:
        return bearer(self.token)


class Api:
    """`create_app()` on Postgres as `prospektor_api`; `owner` is the superuser pool the tests seed and read with."""

    def __init__(self, url: str, **settings: Any):
        self.a, self.b = Tenant("a"), Tenant("b")
        self.owner_engine = create_engine(url, pool_size=4, max_overflow=4)
        # Small pools: the dev server is shared and has 100 connections for every suite at once.
        self.api_engine = create_engine(url, role="prospektor_api", pool_size=12, max_overflow=0)
        self.owner = create_session_factory(self.owner_engine)
        self.sessions = create_session_factory(self.api_engine)
        self.sent: list[tuple[str, str, Any]] = []
        self.announced: list[tuple[str, str, CancelRequest]] = []
        keys = {t.token: t.key for t in (self.a, self.b)} | {t.reader_token: t.reader for t in (self.a, self.b)}
        self.auth = Auth(keys, {t.cookie: t.member for t in (self.a, self.b)})
        self.resources = Resources(
            settings=make_settings(rl_enabled=False, features="scoring,verification", **settings),
            sessions=self.sessions,
            authenticator=self.auth,
            idempotency=PgIdempotencyStore(self.sessions),
        )
        self.app = create_app(resources=self.resources)
        self.app.state.enqueue = self.enqueue
        self.app.dependency_overrides[seams.get_announce] = lambda: self.announce
        self.app.dependency_overrides[seams.get_suggester] = lambda: no_suggestions
        self.app.dependency_overrides[seams.get_stream_timings] = lambda: FAST

    async def enqueue(self, queue: str, task_name: str, message: Any) -> None:
        self.sent.append((queue, task_name, message))

    async def announce(self, org_id: str, search_id: str, request: CancelRequest) -> None:
        self.announced.append((org_id, search_id, request))

    async def seed(self) -> None:
        async with self.owner() as session, session.begin():
            for tenant in (self.a, self.b):
                session.add_all(tenant.rows()[:2])
                await session.flush()
                session.add_all(tenant.rows()[2:])
                await session.flush()
                await credits.grant(session, tenant.org_id, GRANTED, reason="test")

    async def close(self) -> None:
        await asyncio.gather(self.owner_engine.dispose(), self.api_engine.dispose())

    def client(self) -> httpx.AsyncClient:
        return client_of(self.app)

    def session_headers(self, tenant: Tenant) -> dict[str, str]:
        token = csrf_token(self.resources.settings.secret_bytes, tenant.member.session_id or "")
        return {"Cookie": f"__Host-pk_session={tenant.cookie}", "Origin": ORIGIN, "X-CSRF-Token": token}

    async def sql(self, statement: str, **params: Any) -> list[Any]:
        async with self.owner() as session, session.begin():
            result = await session.execute(text(statement), params)
            return list(result.all()) if result.returns_rows else []

    async def balance(self, tenant: Tenant) -> tuple[int, int]:
        async with self.owner() as session:
            assert await credits.verify_balances(session, tenant.org_id) == []
            held = await credits.balance(session, tenant.org_id)
        return held.balance, held.reserved

    async def submit(self, client: httpx.AsyncClient, tenant: Tenant, **body: Any) -> dict[str, Any]:
        answer = await client.post(f"{V2}/searches", headers=tenant.headers, json=SYDNEY | body)
        assert answer.status_code == 202, answer.text
        return answer.json()

    async def become(self, search_id: str, status: str, **columns: Any) -> None:
        """Put a search where a worker would have: the tests of the API do not run the pipeline."""
        sets = ", ".join(f"{name} = :{name}" for name in ("status", *columns))
        await self.sql(f"UPDATE searches SET {sets} WHERE id = :id", id=search_id, status=status, **columns)


@pytest_asyncio.fixture
async def api(pk_migrated_database_url: str) -> AsyncIterator[Api]:
    made = Api(pk_migrated_database_url)
    await made.seed()
    yield made
    await made.close()


async def test_pg_submit_writes_the_search_the_reservation_and_the_plan_task_together(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=40, name="Sydney dentists", categories=["dental_clinic"])
        assert (search["status"], search["progress"]["stage"], search["name"]) == ("queued", "queued", "Sydney dentists")
        assert search["credits"] == {"reserved": 40, "claimed": 0, "spent": None, "breakdown": None}
        assert search["created_by"] == {"type": "api_key", "id": api.a.key_id}
        assert search["params"]["limit"] == 40 and search["params"]["categories"] == ["dental_clinic"]
        again = (await client.get(f"{V2}/searches/{search['id']}", headers=api.a.headers)).json()
        assert again == search
    row = (await api.sql("SELECT * FROM searches WHERE id = :id", id=search["id"]))[0]
    assert (row.org_id, row.origin, row.api_key_id, row.created_by_user_id) == (api.a.org_id, "api", api.a.key_id, None)
    tasks_ = await api.sql("SELECT stage, state FROM search_tasks WHERE search_id = :id", id=search["id"])
    assert [(task.stage, task.state) for task in tasks_] == [("plan", "queued")]
    assert [(queue, name, message.search_id, message.stage) for queue, name, message in api.sent] == [
        ("search", "search.run", search["id"], "plan")
    ]
    assert await api.balance(api.a) == (GRANTED - 40, 40)


async def test_pg_a_session_submits_as_the_dashboard_with_csrf(api: Api) -> None:
    async with api.client() as client:
        refused = await client.post(f"{V2}/searches", headers={"Cookie": f"__Host-pk_session={api.a.cookie}"}, json=SYDNEY)
        assert (refused.status_code, error_of(refused)["code"]) == (403, "csrf_failed")
        answer = await client.post(f"{V2}/searches", headers=api.session_headers(api.a), json=SYDNEY | {"limit": 5})
        assert answer.status_code == 202, answer.text
    row = (await api.sql("SELECT origin, created_by_user_id, api_key_id FROM searches WHERE id = :id", id=answer.json()["id"]))[0]
    assert tuple(row) == ("dashboard", api.a.user_id, None)
    assert answer.json()["created_by"] == {"type": "user", "id": api.a.user_id}


async def test_pg_one_idempotency_key_reserves_once_also_ten_at_a_time(api: Api) -> None:
    headers = api.a.headers | {"Idempotency-Key": f"race-{secrets.token_hex(4)}"}
    body = SYDNEY | {"limit": 10}
    async with api.client() as client:
        answers = await asyncio.gather(*(client.post(f"{V2}/searches", headers=headers, json=body) for _ in range(10)))
        codes = sorted(answer.status_code for answer in answers)
        assert set(codes) <= {202, 409} and 202 in codes
        created = {answer.json()["id"] for answer in answers if answer.status_code == 202}
        assert len(created) == 1
        replay = await client.post(f"{V2}/searches", headers=headers, json=body)
        assert replay.headers["Idempotent-Replayed"] == "true" and replay.json()["id"] in created
    searches = await api.sql("SELECT id, idempotency_key FROM searches WHERE org_id = :org", org=api.a.org_id)
    assert len(searches) == 1 and searches[0].idempotency_key == headers["Idempotency-Key"]
    reserves = await api.sql("SELECT delta FROM credit_ledger WHERE org_id = :org AND kind = 'reserve'", org=api.a.org_id)
    assert [row.delta for row in reserves] == [-10]
    assert await api.balance(api.a) == (GRANTED - 10, 10) and len(api.sent) == 1
    stored_ = await api.sql("SELECT status, response_code FROM idempotency_keys WHERE org_id = :org", org=api.a.org_id)
    assert [tuple(row) for row in stored_] == [("done", 202)]


async def test_pg_concurrent_submits_for_the_last_credits_never_overdraw(api: Api) -> None:
    await api.sql("UPDATE orgs SET credit_balance = 5 WHERE id = :org", org=api.a.org_id)
    await api.sql(
        "INSERT INTO credit_ledger (org_id, delta, kind, reason) VALUES (:org, :delta, 'adjust', 'test')",
        org=api.a.org_id, delta=5 - GRANTED,
    )  # fmt: skip
    async with api.client() as client:
        answers = await asyncio.gather(
            *(client.post(f"{V2}/searches", headers=api.a.headers, json=SYDNEY | {"limit": 2}) for _ in range(6))
        )
    accepted = [answer for answer in answers if answer.status_code == 202]
    refused = [answer for answer in answers if answer.status_code == 402]
    # 5 credits at 2 a search: two full reservations, a third takes the last one, the rest get 402.
    assert len(accepted) + len(refused) == 6 and len(accepted) == 3
    assert sorted(answer.json()["credits"]["reserved"] for answer in accepted) == [1, 2, 2]
    assert all(error_of(answer)["details"] == {"balance": 0, "needed": 1} for answer in refused)
    assert await api.balance(api.a) == (0, 5)
    assert len(await api.sql("SELECT 1 FROM searches WHERE org_id = :org", org=api.a.org_id)) == 3


async def test_pg_no_credits_is_402_and_nothing_is_written(api: Api) -> None:
    await api.sql("UPDATE orgs SET credit_balance = 0 WHERE id = :org", org=api.b.org_id)
    async with api.client() as client:
        answer = await client.post(f"{V2}/searches", headers=api.b.headers, json=SYDNEY)
        small = await client.post(f"{V2}/searches", headers=api.a.headers, json=SYDNEY | {"icp": "clinics", "budget": 1})
    assert (answer.status_code, error_of(answer)["code"]) == (402, "insufficient_credits")
    assert error_of(answer)["details"] == {"balance": 0, "needed": 1}
    assert (small.status_code, error_of(small)["code"]) == (422, "budget_too_small")
    assert await api.sql("SELECT 1 FROM searches WHERE org_id IN (:a, :b)", a=api.a.org_id, b=api.b.org_id) == []
    assert api.sent == []


async def test_pg_the_queue_quota_holds_under_concurrent_submits(api: Api) -> None:
    api.app.dependency_overrides[get_quotas] = lambda: SearchQuotas(max_queued_searches=3)
    async with api.client() as client:
        answers = await asyncio.gather(
            *(client.post(f"{V2}/searches", headers=api.a.headers, json=SYDNEY | {"limit": 1}) for _ in range(8))
        )
    codes = sorted(answer.status_code for answer in answers)
    # Each submit counts under the org's row lock, so exactly the quota gets in and no reservation is left behind.
    assert codes == [202] * 3 + [429] * 5
    assert await api.balance(api.a) == (GRANTED - 3, 3)
    assert len(await api.sql("SELECT 1 FROM searches WHERE org_id = :org", org=api.a.org_id)) == 3


async def test_pg_list_filters_and_pages_newest_first(api: Api) -> None:
    async with api.client() as client:
        made = [await api.submit(client, api.a, limit=1, name=f"search {number}") for number in range(5)]
        await api.submit(client, api.b, limit=1)
        await api.become(made[0]["id"], "done", stage="done")
        newest_first = [search["id"] for search in reversed(made)]
        seen, cursor = [], None
        while True:
            query = "?limit=2&include_total=true" + (f"&cursor={cursor}" if cursor else "")
            page = (await client.get(f"{V2}/searches{query}", headers=api.a.headers)).json()
            assert page["total"] == 5
            seen += [search["id"] for search in page["data"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        assert seen == newest_first
        done = (await client.get(f"{V2}/searches?status=done,partial", headers=api.a.headers)).json()
        assert [search["id"] for search in done["data"]] == [made[0]["id"]] and done["next_cursor"] is None
        named = (await client.get(f"{V2}/searches?q=SEARCH 3", headers=api.a.headers)).json()
        assert [search["name"] for search in named["data"]] == ["search 3"]
        mine = (await client.get(f"{V2}/searches?created_by={api.a.key_id}", headers=api.a.headers)).json()
        assert len(mine["data"]) == 5
        nobody = (await client.get(f"{V2}/searches?created_by={api.b.key_id}", headers=api.a.headers)).json()
        assert nobody["data"] == []
        first = (await client.get(f"{V2}/searches?limit=2", headers=api.a.headers)).json()
        moved = await client.get(f"{V2}/searches?limit=2&status=done&cursor={first['next_cursor']}", headers=api.a.headers)
        assert (moved.status_code, list(error_of(moved)["fields"])) == (422, ["cursor"])
        bad = await client.get(f"{V2}/searches?limit=101", headers=api.a.headers)
        assert bad.status_code == 422


async def test_pg_cancel_a_queued_search_releases_its_reservation_once(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=30)
        answers = await asyncio.gather(
            *(client.post(f"{V2}/searches/{search['id']}/cancel", headers=api.a.headers) for _ in range(10))
        )
    codes = sorted(answer.status_code for answer in answers)
    assert codes == [202] + [409] * 9
    cancelled = next(answer for answer in answers if answer.status_code == 202).json()
    assert (cancelled["status"], cancelled["progress"]["stage"], cancelled["error_code"]) == ("cancelled", "cancelled", "cancelled")
    assert cancelled["credits"]["spent"] == 0
    assert all(error_of(answer)["code"] == "search_not_cancellable" for answer in answers if answer.status_code == 409)
    assert await api.balance(api.a) == (GRANTED, 0)
    kinds = await api.sql("SELECT kind FROM credit_ledger WHERE search_id = :id ORDER BY id", id=search["id"])
    assert [row.kind for row in kinds] == ["reserve", "release"]
    assert [tuple(row) for row in await api.sql("SELECT state FROM search_tasks WHERE search_id = :id", id=search["id"])] == [("cancelled",)]
    # A queued search has no running task to tell.
    assert [request.notify for _, _, request in api.announced] == [False]


async def test_pg_cancel_a_running_search_marks_it_cancelling_and_announces(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=30)
        await api.become(search["id"], "running", stage="processing")
        answers = await asyncio.gather(
            *(client.post(f"{V2}/searches/{search['id']}/cancel", headers=api.a.headers, json={"keep_results": False}) for _ in range(5))
        )
        assert sorted(answer.status_code for answer in answers) == [202] + [409] * 4
        cancelling = next(answer for answer in answers if answer.status_code == 202).json()
        assert cancelling["status"] == "cancelling" and cancelling["progress"]["message"]
        ended = await client.post(f"{V2}/searches/{search['id']}/cancel", headers=api.a.headers)
        assert error_of(ended)["code"] == "search_not_cancellable"
    row = (await api.sql("SELECT cancel_keep_results, cancel_requested_at FROM searches WHERE id = :id", id=search["id"]))[0]
    assert row.cancel_keep_results is False and row.cancel_requested_at is not None
    assert [(org, sid, request.notify, request.keep_results) for org, sid, request in api.announced] == [
        (api.a.org_id, search["id"], True, False)
    ]
    types = await api.sql("SELECT type FROM search_events WHERE search_id = :id ORDER BY seq", id=search["id"])
    assert [row.type for row in types] == ["search.cancelling"]
    # Still held: the finalize task settles it.
    assert await api.balance(api.a) == (GRANTED - 30, 30)


async def test_pg_delete_needs_an_ended_search_and_takes_everything_with_it(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=3)
        active = await client.delete(f"{V2}/searches/{search['id']}", headers=api.a.headers)
        assert (active.status_code, error_of(active)["code"]) == (409, "conflict")
        cancelled = await client.post(f"{V2}/searches/{search['id']}/cancel", headers=api.a.headers)
        assert cancelled.status_code == 202
        reader = await client.delete(f"{V2}/searches/{search['id']}", headers=bearer(api.a.reader_token))
        assert error_of(reader)["code"] == "insufficient_scope"
        gone = await client.delete(f"{V2}/searches/{search['id']}", headers=api.a.headers)
        assert gone.status_code == 204
        assert (await client.get(f"{V2}/searches/{search['id']}", headers=api.a.headers)).status_code == 404
        assert (await client.delete(f"{V2}/searches/{search['id']}", headers=api.a.headers)).status_code == 404
    for table in ("searches", "search_tasks", "search_events"):
        column = "id" if table == "searches" else "search_id"
        assert await api.sql(f"SELECT 1 FROM {table} WHERE {column} = :id", id=search["id"]) == []
    # No refund and no rewrite of history: the ledger keeps its rows.
    assert len(await api.sql("SELECT 1 FROM credit_ledger WHERE search_id = :id", id=search["id"])) == 2


async def test_pg_another_orgs_search_is_404_on_every_route(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=3)
        theirs = search["id"]
        for method, path in (
            ("GET", f"/searches/{theirs}"), ("GET", f"/searches/{theirs}/leads"), ("GET", f"/searches/{theirs}/events"),
            ("GET", f"/searches/{theirs}/export.csv"), ("POST", f"/searches/{theirs}/cancel"), ("DELETE", f"/searches/{theirs}"),
        ):  # fmt: skip
            answer = await client.request(method, f"{V2}{path}", headers=api.b.headers)
            assert (answer.status_code, error_of(answer)["code"]) == (404, "not_found"), (method, path)
        listed = (await client.get(f"{V2}/searches", headers=api.b.headers)).json()
        assert listed["data"] == []
        ledger = (await client.get(f"{V2}/credits/ledger?search_id={theirs}", headers=api.b.headers)).json()
        assert ledger["data"] == []
    row = (await api.sql("SELECT status FROM searches WHERE id = :id", id=theirs))[0]
    assert row.status == "queued" and api.announced == []


async def emit(api: Api, org_id: str, search_id: str, event: Any) -> int:
    async with api.owner() as session, session.begin():
        await set_org(session, org_id)
        await PgEvents(session, org_id).emit(search_id, event)
    return (await api.sql("SELECT event_seq FROM searches WHERE id = :id", id=search_id))[0].event_seq


async def test_pg_progress_of_a_running_search_is_counted_from_tasks_and_leads(api: Api) -> None:
    async with api.client() as client:
        search = await api.submit(client, api.a, limit=30)
        search_id = search["id"]
        await api.become(search_id, "running", stage="processing", found_count=12)
        await emit(api, api.a.org_id, search_id, StageStarted(stage="crawl", total=4, cached=1))
        for number, state in enumerate(("succeeded", "failed", "running", "pending")):
            await api.sql(
                "INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state)"
                " VALUES (:s, :lead, 'crawl', :org, 'crawl', :state)",
                s=search_id, lead=f"lead_{number}", org=api.a.org_id, state=state,
            )  # fmt: skip
        found = (await client.get(f"{V2}/searches/{search_id}", headers=api.a.headers)).json()
    progress = found["progress"]
    assert (progress["stage"], progress["discovered"], progress["leads"]) == ("crawling", 12, 0)
    assert (progress["crawl_total"], progress["crawl_done"], progress["crawl_cached"]) == (4, 2, 1)
    assert "Crawling 4 websites" in progress["message"] and progress["verify_total"] is None


async def test_pg_stream_replays_from_last_event_id_then_follows_to_the_end(api: Api) -> None:
    channel = MemoryChannel()
    api.app.dependency_overrides[seams.get_subscribe] = lambda: channel
    async with api.client() as client:
        search_id = (await api.submit(client, api.a, limit=30))["id"]
        await api.become(search_id, "running", stage="processing", found_count=3)
        for done in range(1, 6):
            await emit(api, api.a.org_id, search_id, StageProgress(stage="crawl", done=done, total=10, failed=0))

        async def worker() -> None:
            while not channel.listeners(search_id):
                await asyncio.sleep(0.005)
            for done in range(6, 11):
                seq = await emit(api, api.a.org_id, search_id, StageProgress(stage="crawl", done=done, total=10, failed=0))
                # Every other publish is lost: the stream fills the gap from Postgres.
                if seq % 2:
                    await channel.publish(search_id, {"seq": seq, "type": "stage.progress", "stage": "crawl", "at": "", "data": {}, "message": ""})
            await api.become(search_id, "done", stage="done")

        working = asyncio.create_task(worker())
        answer = await client.get(f"{V2}/searches/{search_id}/events", headers=api.a.headers | {"Last-Event-ID": "3"})
        await working
    frames = parse(answer.text)
    assert [seq for event, seq, _ in frames if event == "status"] == [4, 5, 6, 7, 8, 9, 10]
    event, _, final = frames[-1]
    assert event == "end" and (final["id"], final["status"]) == (search_id, "done")
    snapshot = next(data for kind, _, data in frames if kind == "progress")
    assert snapshot["stage"] and snapshot["credits"] == {"reserved": 30, "claimed": 0}
    first_status = next(data for kind, _, data in frames if kind == "status")
    assert set(first_status) == {"seq", "at", "stage", "message", "type", "data"}


async def test_pg_credits_ledger_usage_and_limits(api: Api) -> None:
    async with api.client() as client:
        searches = [await api.submit(client, api.a, limit=5) for _ in range(3)]
        await client.post(f"{V2}/searches/{searches[0]['id']}/cancel", headers=api.a.headers)
        await api.become(searches[1]["id"], "running", stage="planning")
        held = (await client.get(f"{V2}/credits", headers=bearer(api.a.reader_token))).json()
        assert (held["balance"], held["reserved"]) == (GRANTED - 10, 10)
        assert held["costs"]["per_lead"] == 1 and held["costs"]["placeholder"] is True

        entries, cursor = [], None
        while True:
            query = "?limit=2" + (f"&cursor={cursor}" if cursor else "")
            page = (await client.get(f"{V2}/credits/ledger{query}", headers=api.a.headers)).json()
            entries += page["data"]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        # grant, three reserves, one release: newest first, no entry twice.
        assert [entry["kind"] for entry in entries] == ["release", "reserve", "reserve", "reserve", "grant"]
        assert [entry["id"] for entry in entries] == sorted({entry["id"] for entry in entries}, reverse=True)
        assert sum(entry["delta"] for entry in entries) == held["balance"]
        assert set(entries[0]) == {"id", "delta", "kind", "metric", "source", "units", "unit_cost", "search_id",
                                   "ref_type", "ref_id", "reason", "actor", "created_at"}  # fmt: skip
        of_one = (await client.get(f"{V2}/credits/ledger?search_id={searches[0]['id']}&kind=reserve", headers=api.a.headers)).json()
        assert [entry["delta"] for entry in of_one["data"]] == [-5]
        future = (await client.get(f"{V2}/credits/ledger?from=2999-01-01T00:00:00Z", headers=api.a.headers)).json()
        assert future["data"] == []

        today = datetime.now(UTC).date()
        window = f"from={today - timedelta(days=1)}&to={today}"
        used = (await client.get(f"{V2}/usage?{window}&metric=searches&group_by=day,month", headers=api.a.headers)).json()
        assert used["from"] == str(today - timedelta(days=1)) and used["to"] == str(today)
        assert used["data"] == [{"day": str(today), "month": today.strftime("%Y-%m"), "metric": "searches", "source": None,
                                 "key_owner": None, "api_key_id": None, "value": 3, "est_cost_usd": 0.0}]  # fmt: skip
        other = (await client.get(f"{V2}/usage?{window}", headers=api.b.headers)).json()
        assert other["data"] == []

        limits = (await client.get(f"{V2}/limits", headers=api.a.headers)).json()
        assert (limits["max_running_searches"], limits["running_searches"]) == (3, 1)
        submit_class = [entry for entry in limits["classes"] if entry["name"] == "search_submit"]
        assert {"name": "search_submit", "per": "org", "rate_per_min": 20.0, "burst": 10} in submit_class
        await api.sql("""UPDATE orgs SET settings = '{"max_running_searches": 7}' WHERE id = :org""", org=api.a.org_id)
        assert (await client.get(f"{V2}/limits", headers=api.a.headers)).json()["max_running_searches"] == 7


async def test_pg_estimate_reads_the_balance_and_caches_the_geocode(api: Api) -> None:
    asked: list[str] = []
    name = f"Austin {secrets.token_hex(4)}"

    async def geocoder(query: str) -> Place:
        asked.append(query)
        return Place(name=name, lat=30.27, lng=-97.74, bbox=AUSTIN.bbox)

    api.app.dependency_overrides[seams.get_geocoder] = lambda: geocoder
    api.app.dependency_overrides[seams.get_place_counts] = lambda: seams.PlaceCounts(Path("/nonexistent"))
    body = {"category": "dentist", "region": name, "icp": "family practices", "limit": 100}
    async with api.client() as client:
        first = await client.post(f"{V2}/searches/estimate", headers=bearer(api.a.reader_token), json=body)
        second = await client.post(f"{V2}/searches/estimate", headers=bearer(api.a.reader_token), json=body)
        resolved = await client.get(f"{V2}/regions/resolve?q={name}", headers=api.a.headers)
    assert first.status_code == 200, first.text
    found = first.json()
    assert found == second.json() and asked == [name]
    assert found["region"]["name"] == name and found["categories"][0]["id"] == "dental_clinic"
    assert (found["candidates"], found["cost"]["unit"], found["cost"]["max"]) == (None, 2, 200)
    assert (found["balance"], found["affordable_leads"]) == (GRANTED, GRANTED // 2)
    assert resolved.json()["data"] == [{"name": name, "lat": 30.27, "lng": -97.74, "bbox": [-97.94, 30.1, -97.56, 30.52], "country": None, "kind": None}]

    # A suggestion that was shown is stored under its own name: choosing it never asks the geocoder.
    label = f"Delhi {secrets.token_hex(4)}, India"
    chosen = DELHIS[0].model_copy(update={"name": label})

    async def suggest(query: str, limit: int) -> list[photon.Suggestion]:
        return [chosen]

    api.app.dependency_overrides[seams.get_suggester] = lambda: suggest
    async with api.client() as client:
        shown = await client.get(f"{V2}/regions/resolve?q=delh", headers=api.a.headers)
        priced = await client.post(f"{V2}/searches/estimate", headers=bearer(api.a.reader_token), json=body | {"region": label})
    assert [place["name"] for place in shown.json()["data"]] == [label]
    assert priced.status_code == 200 and priced.json()["region"]["name"] == label and asked == [name]
    # Nothing was created or spent.
    assert await api.balance(api.a) == (GRANTED, 0)
    assert await api.sql("SELECT 1 FROM searches WHERE org_id = :org", org=api.a.org_id) == []


# End to end: submit over HTTP, run the search handlers, read the leads over HTTP


@pytest.fixture
def in_memory_queue():
    from test_workers import HANDLERS

    from prospektor.tasks import registry
    from prospektor.workers import runtime

    registry.clear()
    tasks.use_in_memory()
    for name, handler in HANDLERS.items():
        tasks.task(name)(handler)
    yield
    runtime.configure(None)
    registry.clear()
    tasks.use_redis()


async def test_pg_a_search_submitted_over_http_runs_and_its_leads_read_back_the_same(api: Api, in_memory_queue) -> None:
    from test_stages import FakePlaces
    from test_workers import EVERYWHERE, Harness, businesses

    from prospektor.storage.leads import PgLeads
    from prospektor.workers import runtime

    crawl_engine = create_engine(str(api.owner_engine.url.render_as_string(hide_password=False)), pool_size=5, max_overflow=5)
    workers = Harness(api.owner, create_session_factory(crawl_engine), FakePlaces(businesses(6)))
    runtime.configure(workers.runtime)

    async def to_the_workers(queue: str, task_name: str, message: Any) -> None:
        key = TaskKey(org_id=message.org_id, search_id=message.search_id, lead_id=message.lead_id, stage=message.stage, queue=queue)
        await workers.send([key])

    api.app.state.enqueue = to_the_workers
    try:
        async with api.client() as client:
            search = await api.submit(client, api.a, **EVERYWHERE)
            await workers.drain()
            done = (await client.get(f"{V2}/searches/{search['id']}", headers=api.a.headers)).json()
            assert (done["status"], done["progress"]["stage"], done["progress"]["leads"]) == ("done", "done", 6)
            assert done["summary"]["leads"] == 6 and done["region"] is not None
            assert done["credits"]["spent"] == 6 and done["credits"]["breakdown"][0]["metric"] == "lead"
            page = (await client.get(f"{V2}/searches/{search['id']}/leads?limit=200&include_total=true", headers=api.a.headers)).json()
            events_ = parse((await client.get(f"{V2}/searches/{search['id']}/events", headers=api.a.headers)).text)
        assert (page["complete"], page["total"], page["next_cursor"]) == (True, 6, None)
        async with api.owner() as session:
            stored_leads = {lead.id: lead for lead in await PgLeads(session, api.a.org_id).list(search["id"])}
        assert {lead["id"] for lead in page["data"]} == set(stored_leads)
        for lead in page["data"]:
            kept = stored_leads[lead["id"]]
            assert sorted({email["value"] for email in lead["emails"]}) == sorted({email.value for email in kept.emails})
            assert sorted({phone["value"] for phone in lead["phones"]}) == sorted({phone.value for phone in kept.phones})
            assert (lead["name"], lead["crawl_status"], lead["search_id"]) == (kept.name, kept.crawl_status, search["id"])
            # Provenance on every value: where it came from and when.
            for contact in (*lead["emails"], *lead["phones"]):
                assert contact["source"] in ("overture", "site_crawl") and contact["fetched_at"] and contact["key_owner"] == "platform"
            assert lead["sources"][0]["source"] == "overture"
        assert events_[-1][0] == "end" and events_[-1][2]["status"] == "done"
        seqs = [seq for event, seq, _ in events_ if event == "status"]
        assert seqs == list(range(1, len(seqs) + 1))
        assert await api.balance(api.a) == (GRANTED - 6, 0)
    finally:
        await crawl_engine.dispose()
