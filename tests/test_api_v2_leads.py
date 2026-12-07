"""The lead endpoints of API v2 and the leads of a search.

As in `test_api_v2_searches.py`: first what needs no service, then, from the `test_pg_` tests on, a real
Postgres as the `prospektor_api` role, skipped unless `PROSPEKTOR_TEST_DATABASE_URL` is set.
"""

import asyncio
import csv
import io
import re
import secrets
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from test_api_v2_core import SECRET, error_of
from test_api_v2_searches import (  # noqa: F401  (fixtures)
    NOW,
    V2,
    Api,
    Fakes,
    Recording,
    api,
    bearer,
    fakes,
    search_row,
    sql_of,
    stub_search_storage,
)
from test_stages import dataset_lead

from prospektor.core import ids
from prospektor.core.models import Contact
from prospektor.interfaces.api_v2 import exports_csv, lead_listing
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.lead_listing import _position, lead_filter, sort_of
from prospektor.interfaces.api_v2.pagination import binding_of, encode_cursor
from prospektor.interfaces.api_v2.presenters.leads import data_tags, lead_of
from prospektor.interfaces.api_v2.schemas.leads import BulkAction, LeadSelection
from prospektor.interfaces.api_v2.settings import _secret_bytes
from prospektor.storage import lead_edits, lead_reads, suppression_store
from prospektor.storage.lead_reads import LEADS, LeadFilter, LeadSort
from prospektor.storage.leads import PgLeads
from prospektor.storage.suppression import LoadedSuppression

pytestmark = pytest.mark.asyncio

SECRET_BYTES = _secret_bytes(SECRET)


# Rows as the readers return them


def lead_row(lead_id: str = "lead_01", **overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = dict(
        id=lead_id, org_id="org_a", search_id="srch_01", place_key="pk1", name="Austin Riverbend Dental",
        category="dental_clinic", address="2206 W Parmer Ln", locality="Austin", postcode="78727", region="TX",
        country="US", lat=30.417645, lng=-97.699036, website="https://www.riverbenddental.com/",
        domain="riverbenddental.com", confidence=0.99, crawl_status="ok", icp_score=82,
        icp_reasons=["Family practice"], icp_signals={"services": ["general dentistry"]},
        outreach_angle="Lead with online booking.", outreach_opener="Hi team", created_at=NOW, sort_key=0.99,
    )  # fmt: skip
    return SimpleNamespace(**values | overrides)


def contact_row(kind: str, value: str, source: str = "overture", **overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = dict(
        lead_id="lead_01", kind=kind, value=value, source=source, key_scope="platform", via_source=None,
        page_url=None, confirmed_on_site=False, email_kind="generic" if kind == "email" else None, mx=None,
        verification=None, verified_at=None, fetched_at=NOW, rank=0,
    )  # fmt: skip
    return SimpleNamespace(**values | overrides)


def source_row(source: str = "overture", **overrides: Any) -> SimpleNamespace:
    values = dict(lead_id="lead_01", source=source, source_record_id="08f", fetched_at=NOW, key_scope="platform", via_source=None)
    return SimpleNamespace(**values | overrides)


def suppressing(*values: str) -> LoadedSuppression:
    from prospektor.core.suppression import _hash, normalise

    return LoadedSuppression({(kind, _hash(value)) for kind, value in map(normalise, values)})


# Shaping and the suppression seam


async def test_a_lead_carries_provenance_on_every_value() -> None:
    contacts = [
        contact_row("email", "patients@riverbenddental.com", "overture", confirmed_on_site=True),
        contact_row("email", "patients@riverbenddental.com", "site_crawl", page_url="https://www.riverbenddental.com/contact", mx=True, verification="ok", verified_at=NOW),
        contact_row("phone", "+15125550124"),
        contact_row("social", "https://www.facebook.com/148103151908946"),
        contact_row("website", "https://www.riverbenddental.com/"),
    ]  # fmt: skip
    lead = lead_of(lead_row(), contacts, [source_row()], ["list_1"]).model_dump(mode="json")
    # One entry per source of a value; clients group by `value`.
    assert [(email["value"], email["source"], email["page"]) for email in lead["emails"]] == [
        ("patients@riverbenddental.com", "overture", None),
        ("patients@riverbenddental.com", "site_crawl", "https://www.riverbenddental.com/contact"),
    ]
    assert lead["emails"][1] == {
        "value": "patients@riverbenddental.com", "source": "site_crawl", "page": "https://www.riverbenddental.com/contact",
        "confirmed": False, "kind": "generic", "mx": True, "verification": "ok", "verified_at": "2026-10-04T09:30:00Z",
        "fetched_at": "2026-10-04T09:30:00Z", "key_owner": "platform",
    }  # fmt: skip
    assert lead["emails"][0]["confirmed"] is True and lead["phones"][0]["kind"] is None
    assert lead["socials"] == ["https://www.facebook.com/148103151908946"]
    assert lead["sources"] == [{"source": "overture", "source_id": "08f", "fetched_at": "2026-10-04T09:30:00Z"}]
    assert (lead["list_ids"], lead["pushed_to"], lead["data_tags"]) == (["list_1"], [], [])
    assert (lead["search_id"], lead["place_key"], lead["created_at"]) == ("srch_01", "pk1", "2026-10-04T09:30:00Z")
    assert "site_text" not in lead and "sort_key" not in lead


async def test_customer_key_values_tag_the_lead() -> None:
    contacts = [contact_row("phone", "+1512", "google_places", key_scope="customer"),
                contact_row("email", "a@b.com", "site_crawl", via_source="google_places")]  # fmt: skip
    assert data_tags(contacts, [source_row("overture")]) == ["google_places"]
    assert data_tags([], [source_row("apollo", key_scope="customer")]) == ["apollo"]


async def test_every_shaped_lead_passes_the_suppression_store(monkeypatch) -> None:
    """One implementation of the rule (`suppression_store`); `shape` is where every route meets it."""
    rows = [lead_row("lead_01"), lead_row("lead_02", website="https://other.example/", domain="other.example")]
    contacts = {"lead_02": [contact_row("email", "owner@riverbenddental.com", lead_id="lead_02"),
                            contact_row("email", "front@gmail.com", lead_id="lead_02"),
                            contact_row("phone", "+15125550124", lead_id="lead_02")]}  # fmt: skip
    asked: dict[str, Any] = {}

    async def contacts_of(session, org_id, lead_ids):
        return contacts

    async def nothing(session, org_id, lead_ids):
        return {}

    async def matching(session, org_id, *, emails=(), sites=()):
        asked.update(org=org_id, emails=sorted(emails), sites=sorted(sites))
        return suppressing("riverbenddental.com")

    monkeypatch.setattr(lead_reads, "contacts_of", contacts_of)
    monkeypatch.setattr(lead_reads, "sources_of", nothing)
    monkeypatch.setattr(lead_reads, "list_ids_of", nothing)
    monkeypatch.setattr(suppression_store, "matching", matching)
    shaped = await lead_listing.shape(None, "org_a", rows)
    assert asked == {"org": "org_a", "emails": ["front@gmail.com", "owner@riverbenddental.com"],
                     "sites": ["https://other.example/", "https://www.riverbenddental.com/"]}  # fmt: skip
    # The lead on the suppressed site is omitted; the other loses the address at that domain only.
    assert [lead.id for lead in shaped] == ["lead_02"]
    assert [email.value for email in shaped[0].emails] == ["front@gmail.com"] and len(shaped[0].phones) == 1


# Filters, sort and cursors


async def test_default_sort_is_score_for_a_scored_search_else_confidence() -> None:
    assert sort_of(None, None) == LeadSort(key="confidence", descending=True)
    assert sort_of(None, search_row(params={"icp": None})) == LeadSort(key="confidence", descending=True)
    assert sort_of(None, search_row(params={"icp": "family practices"})) == LeadSort(key="score", descending=True)
    assert sort_of("name", None) == LeadSort(key="name") and str(sort_of("-created_at", None)) == "-created_at"
    for bad in ("price", "-", "score,name", ""):
        with pytest.raises(ApiError) as refused:
            sort_of(bad, None)
        assert refused.value.fields.keys() == {"sort"}


async def test_every_filter_compiles_and_names_the_org() -> None:
    everything = LeadFilter(
        search_id="srch_1", list_id="list_1", q="smile_", has_email=True, has_phone=False, has_website=True,
        verified=True, verification="ok,unverified", email_kind="generic", min_score=10, max_score=90, pushed_to="none",
        category="dental_clinic,cafe", country="au", locality="Sydney", source="overture", crawl_status="ok",
        created_after=NOW, created_before=NOW,
    )  # fmt: skip
    low, high = lead_reads.search_id_range(NOW)
    assert (low, high) == (ids.time_prefix("lead", NOW), ids.time_prefix("lead", NOW) + "~")
    for sort in ("score", "-score", "confidence", "-confidence", "name", "-name", "created_at", "-created_at"):
        session = Recording()
        await lead_reads.page(session, "org_a", everything, LeadSort.parse(sort), limit=51, after=(1, "lead_x"), id_range=(low, high))
        sql = sql_of(session.statements[0])
        assert "leads.org_id = " in sql and "leads.id >= " in sql and "leads.id < " in sql
        assert "lead_contacts.org_id = " in sql and "list_leads.org_id = " in sql and "lead_sources.org_id = " in sql
        assert "ORDER BY" in sql and "LIMIT" in sql.rsplit("ORDER BY", 1)[1]
        descending = sort.startswith("-")
        assert ("leads.id DESC" in sql) == descending and (") < (" in sql) == descending
    # Unscored leads sort last in both directions.
    assert sql_of(_page_query("-score")).rstrip().endswith("DESC") and "coalesce(leads.icp_score" in sql_of(_page_query("-score"))
    assert _page_query("-score").compile(dialect=postgresql.dialect()).params["coalesce_1"] == -1
    assert _page_query("score").compile(dialect=postgresql.dialect()).params["coalesce_1"] == 101
    # A connection that holds no push link matches nothing until `sync_links` exists; `none` matches all.
    assert "false" in sql_of(select(LEADS.c.id).where(*lead_reads.conditions("org_a", LeadFilter(pushed_to="conn_1"))))
    assert "false" not in sql_of(select(LEADS.c.id).where(*lead_reads.conditions("org_a", LeadFilter(pushed_to="none"))))


def _page_query(sort: str):
    parsed = LeadSort.parse(sort)
    value = lead_reads._sort_value(parsed)
    return select(LEADS, value.label("sort_key")).order_by(value.desc() if parsed.descending else value.asc())


async def test_filter_values_are_validated() -> None:
    with pytest.raises(ApiError) as refused:
        lead_listing.check_filter(LeadFilter(verification="ok,maybe"))
    assert refused.value.fields.keys() == {"verification"}
    lead_listing.check_filter(LeadFilter(verification="ok, catch_all,unverified"))
    with pytest.raises(ValidationError):
        LeadFilter(colour="red")
    with pytest.raises(ValidationError):
        LeadFilter(min_score=101)
    naive = lead_filter(created_after=datetime(2026, 1, 1), verification=None, q=None, min_score=None, max_score=None)
    assert naive.created_after == datetime(2026, 1, 1, tzinfo=UTC)


async def test_cursor_positions_come_back_in_the_column_types() -> None:
    assert _position(LeadSort.parse("-confidence"), {"k": 0.875, "id": "lead_1"}) == (0.875, "lead_1")
    assert _position(LeadSort.parse("name"), {"k": "smile dental", "id": "lead_1"}) == ("smile dental", "lead_1")
    when = datetime(2026, 10, 4, 9, 30, 0, 123456, tzinfo=UTC)
    assert _position(LeadSort.parse("created_at"), {"k": str(when), "id": "lead_1"}) == (when, "lead_1")
    for broken in ({"id": "lead_1"}, {"k": 1}, {"k": None, "id": "lead_1"}, {"k": 1, "id": 7}):
        with pytest.raises(ApiError):
            _position(LeadSort.parse("-score"), broken)
    with pytest.raises(ApiError):
        _position(LeadSort.parse("created_at"), {"k": "yesterday", "id": "lead_1"})


def stub_leads(monkeypatch: pytest.MonkeyPatch, rows: list[SimpleNamespace]) -> list[dict[str, Any]]:
    """`lead_reads` over a list sorted by `(sort_key, id)` descending; records what each page was asked."""
    asked: list[dict[str, Any]] = []

    async def page(session, org_id, wanted, sort, *, limit, after=None, id_range=None):
        asked.append({"org": org_id, "filter": wanted, "sort": str(sort), "after": after, "id_range": id_range})
        mine = sorted((row for row in rows if row.org_id == org_id), key=lambda row: (row.sort_key, row.id), reverse=True)
        if after is not None:
            mine = [row for row in mine if (row.sort_key, row.id) < tuple(after)]
        return mine[:limit]

    async def count(session, org_id, wanted, id_range=None):
        return sum(1 for row in rows if row.org_id == org_id)

    async def get(session, org_id, lead_id):
        return next((row for row in rows if row.id == lead_id and row.org_id == org_id), None)

    async def nothing(session, org_id, *args, **kwargs):
        return {}

    async def none(session, org_id, *args, **kwargs):
        return []

    async def no_suppression(session, org_id, *, emails=(), sites=()):
        return LoadedSuppression(set())

    monkeypatch.setattr(lead_reads, "page", page)
    monkeypatch.setattr(lead_reads, "count", count)
    monkeypatch.setattr(lead_reads, "get", get)
    for name in ("contacts_of", "sources_of", "list_ids_of"):
        monkeypatch.setattr(lead_reads, name, nothing)
    for name in ("other_searches", "lists_of"):
        monkeypatch.setattr(lead_reads, name, none)
    monkeypatch.setattr(suppression_store, "matching", no_suppression)
    return asked


async def test_pages_walk_every_lead_once_and_a_cursor_is_bound_to_its_query(fakes: Fakes, monkeypatch) -> None:
    rows = [lead_row(f"lead_{number:02d}", sort_key=round(1 - (number // 3) * 0.1, 2), confidence=0.5) for number in range(11)]
    rows.append(lead_row("lead_other", org_id="org_b"))
    asked = stub_leads(monkeypatch, rows)
    stub_search_storage(monkeypatch, {})
    seen, cursor = [], None
    async with fakes.client() as client:
        while True:
            query = "?limit=4&has_email=true&include_total=true" + (f"&cursor={cursor}" if cursor else "")
            page = (await client.get(f"{V2}/leads{query}", headers=bearer("pk_live_ro"))).json()
            assert page["total"] == 11 and "complete" in page and page["complete"] is None
            seen += [lead["id"] for lead in page["data"]]
            cursor = page["next_cursor"]
            if cursor is None:
                break
        # Ties on the sort value are broken by the id, so no lead repeats or goes missing.
        assert sorted(seen) == [f"lead_{number:02d}" for number in range(11)] and len(asked) == 3
        assert asked[0]["sort"] == "-confidence" and asked[0]["filter"].has_email is True and asked[1]["after"] is not None
        first = (await client.get(f"{V2}/leads?limit=4&has_email=true", headers=bearer("pk_live_ro"))).json()["next_cursor"]
        for moved in ("limit=4&has_email=false", "limit=4&has_email=true&sort=name", "limit=4"):
            refused = await client.get(f"{V2}/leads?{moved}&cursor={first}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, list(error_of(refused)["fields"])) == (422, ["cursor"]), moved
        for bad in ("limit=0", "limit=201", "sort=price", "min_score=101", "verification=maybe", "email_kind=robot"):
            refused = await client.get(f"{V2}/leads?{bad}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, error_of(refused)["code"]) == (422, "validation_failed"), bad


async def test_a_cursor_cannot_be_forged_or_moved_between_orgs_lists(fakes: Fakes, monkeypatch) -> None:
    stub_leads(monkeypatch, [])
    stub_search_storage(monkeypatch, {})
    other_list = encode_cursor(SECRET_BYTES, {"k": 0.5, "id": "lead_1"}, binding_of(list="searches", filter={}))
    unsigned = encode_cursor(bytes(32), {"k": 0.5, "id": "lead_1"}, binding_of(list="leads", filter=LeadFilter().model_dump(mode="json"), sort="-confidence"))
    async with fakes.client() as client:
        for cursor in (other_list, unsigned, "x"):
            refused = await client.get(f"{V2}/leads?cursor={cursor}", headers=bearer("pk_live_ro"))
            assert (refused.status_code, list(error_of(refused)["fields"])) == (422, ["cursor"])


async def test_leads_of_a_search_are_pruned_to_its_month_and_say_whether_it_ended(fakes: Fakes, monkeypatch) -> None:
    asked = stub_leads(monkeypatch, [lead_row("lead_01")])
    searches = {"srch_run": search_row(id="srch_run", status="running", found_count=1, params={"icp": "x"}),
                "srch_done": search_row(id="srch_done", status="done", found_count=1)}  # fmt: skip
    stub_search_storage(monkeypatch, searches)
    async with fakes.client() as client:
        running = (await client.get(f"{V2}/searches/srch_run/leads?search_id=srch_other", headers=bearer("pk_live_ro"))).json()
        done = (await client.get(f"{V2}/searches/srch_done/leads", headers=bearer("pk_live_ro"))).json()
        wide = await client.get(f"{V2}/leads?search_id=srch_done", headers=bearer("pk_live_ro"))
        missing = await client.get(f"{V2}/leads?search_id=srch_of_another_org", headers=bearer("pk_live_ro"))
    assert (running["complete"], done["complete"]) == (False, True)
    # The path decides the search; the id range of that search is on every query for it.
    assert asked[0]["filter"].search_id == "srch_run" and asked[0]["sort"] == "-score"
    assert asked[0]["id_range"] == asked[1]["id_range"] == asked[2]["id_range"] == lead_reads.search_id_range(NOW)
    assert asked[1]["sort"] == "-confidence" and wide.status_code == 200
    assert missing.status_code == 200 and asked[3]["id_range"] is None


async def test_get_a_lead_with_its_activity_and_404s(fakes: Fakes, monkeypatch) -> None:
    stub_leads(monkeypatch, [lead_row("lead_mine"), lead_row("lead_theirs", org_id="org_b")])

    async def other_searches(session, org_id, lead):
        return [SimpleNamespace(id="srch_02", name="Older", created_at=NOW)]

    async def lists_of(session, org_id, lead_id):
        return [SimpleNamespace(id="list_1", name="Shortlist")]

    monkeypatch.setattr(lead_reads, "other_searches", other_searches)
    monkeypatch.setattr(lead_reads, "lists_of", lists_of)
    async with fakes.client() as client:
        found = (await client.get(f"{V2}/leads/lead_mine", headers=bearer("pk_live_ro"))).json()
        assert found["id"] == "lead_mine" and found["activity"] == {
            "searches": [{"id": "srch_02", "name": "Older", "created_at": "2026-10-04T09:30:00Z"}],
            "lists": [{"id": "list_1", "name": "Shortlist"}],
            "pushes": [],
        }
        for lead_id in ("lead_theirs", "lead_none"):
            answer = await client.get(f"{V2}/leads/{lead_id}", headers=bearer("pk_live_ro"))
            assert (answer.status_code, error_of(answer)["code"]) == (404, "not_found")

        async def blocked(session, org_id, *, emails=(), sites=()):
            return suppressing("riverbenddental.com")

        monkeypatch.setattr(suppression_store, "matching", blocked)
        hidden = await client.get(f"{V2}/leads/lead_mine", headers=bearer("pk_live_ro"))
        assert hidden.status_code == 404
        assert (await client.get(f"{V2}/leads", headers=bearer("pk_live_ro"))).json()["data"] == []


# Bulk actions and delete, over fakes


async def test_a_selection_is_ids_or_a_filter() -> None:
    assert LeadSelection(ids=["lead_1"]).filter is None
    assert LeadSelection(filter={"has_email": True}, exclude_ids=["lead_2"]).filter.has_email is True
    for bad in ({}, {"ids": ["a"], "filter": {}}, {"ids": []}, {"ids": ["a"], "exclude_ids": ["b"]}, {"filter": {"colour": 1}}):
        with pytest.raises(ValidationError):
            LeadSelection(**bad)
    with pytest.raises(ValidationError):
        BulkAction(action="explode", selection={"ids": ["a"]})


async def test_bulk_actions_over_http(fakes: Fakes, monkeypatch) -> None:
    calls: list[tuple[Any, ...]] = []

    async def matching_ids(session, org_id, wanted, *, only=None, exclude=(), limit, id_range=None):
        calls.append(("select", org_id, wanted, only, tuple(exclude), limit))
        return list(only) if only is not None else [f"lead_{number}" for number in range(12)][:limit]

    async def lock_list(session, org_id, list_id):
        return list_id == "list_1"

    def action(name: str, affected: int):
        async def run(session, org_id, *args, **kwargs):
            calls.append((name, org_id, args, kwargs))
            return affected

        return run

    monkeypatch.setattr(lead_reads, "matching_ids", matching_ids)
    monkeypatch.setattr(lead_edits, "lock_list", lock_list)
    monkeypatch.setattr(lead_edits, "add_to_list", action("add", 2))
    monkeypatch.setattr(lead_edits, "remove_from_list", action("remove", 1))
    monkeypatch.setattr(lead_edits, "delete", action("delete", 3))
    monkeypatch.setattr(lead_edits, "suppress", action("suppress", 3))
    headers = bearer("pk_live_rw")
    by_ids = {"ids": ["lead_1", "lead_2", "lead_3"]}
    async with fakes.client() as client:
        added = await client.post(f"{V2}/leads/bulk", headers=headers, json={"action": "add_to_list", "selection": by_ids, "list_id": "list_1"})
        assert added.json() == {"matched": 3, "affected": 2}
        removed = await client.post(f"{V2}/leads/bulk", headers=headers, json={"action": "remove_from_list", "selection": by_ids, "list_id": "list_1"})
        assert removed.json() == {"matched": 3, "affected": 1}
        suppressed = await client.post(
            f"{V2}/leads/bulk", headers=headers,
            json={"action": "suppress", "selection": {"filter": {"search_id": "srch_1"}, "exclude_ids": ["lead_9"]}, "reason": "asked"},
        )  # fmt: skip
        assert suppressed.json() == {"matched": 12, "affected": 3}
        assert calls[-2][2] == LeadFilter(search_id="srch_1") and calls[-2][4] == ("lead_9",)
        assert calls[-1][3] == {"reason": "asked", "user_id": None}
        no_list = await client.post(f"{V2}/leads/bulk", headers=headers, json={"action": "add_to_list", "selection": by_ids})
        assert error_of(no_list)["fields"].keys() == {"list_id"}
        missing = await client.post(f"{V2}/leads/bulk", headers=headers, json={"action": "add_to_list", "selection": by_ids, "list_id": "list_of_b"})
        assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")
        shapeless = await client.post(f"{V2}/leads/bulk", headers=headers, json={"action": "delete", "selection": {}})
        assert shapeless.status_code == 422


async def test_a_selection_past_the_limit_is_422(monkeypatch) -> None:
    fakes = Fakes(bulk_selection_max=10)

    async def matching_ids(session, org_id, wanted, *, only=None, exclude=(), limit, id_range=None):
        assert limit == 11
        return [f"lead_{number}" for number in range(11)]

    async def never(*args, **kwargs):
        raise AssertionError("nothing may be changed")

    monkeypatch.setattr(lead_reads, "matching_ids", matching_ids)
    monkeypatch.setattr(lead_edits, "delete", never)
    async with fakes.client() as client:
        for selection in ({"filter": {}}, {"ids": [f"lead_{number}" for number in range(11)]}):
            answer = await client.post(f"{V2}/leads/bulk", headers=bearer("pk_live_rw"), json={"action": "delete", "selection": selection})
            assert (answer.status_code, error_of(answer)["code"]) == (422, "selection_too_large")
            assert error_of(answer)["details"] == {"limit": 10}


async def test_bulk_honours_an_idempotency_key(fakes: Fakes, monkeypatch) -> None:
    runs: list[int] = []

    async def matching_ids(session, org_id, wanted, *, only=None, exclude=(), limit, id_range=None):
        return list(only or [])

    async def delete(session, org_id, lead_ids):
        runs.append(len(lead_ids))
        return len(lead_ids)

    monkeypatch.setattr(lead_reads, "matching_ids", matching_ids)
    monkeypatch.setattr(lead_edits, "delete", delete)
    headers = bearer("pk_live_rw") | {"Idempotency-Key": "bulk-1"}
    body = {"action": "delete", "selection": {"ids": ["lead_1"]}}
    async with fakes.client() as client:
        first = await client.post(f"{V2}/leads/bulk", headers=headers, json=body)
        again = await client.post(f"{V2}/leads/bulk", headers=headers, json=body)
    assert first.json() == again.json() == {"matched": 1, "affected": 1} and runs == [1]
    assert again.headers["Idempotent-Replayed"] == "true"


async def test_delete_a_lead_over_http(fakes: Fakes, monkeypatch) -> None:
    async def delete(session, org_id, lead_ids):
        return 1 if list(lead_ids) == ["lead_mine"] and org_id == "org_a" else 0

    monkeypatch.setattr(lead_edits, "delete", delete)
    async with fakes.client() as client:
        assert (await client.delete(f"{V2}/leads/lead_mine", headers=bearer("pk_live_rw"))).status_code == 204
        missing = await client.delete(f"{V2}/leads/lead_theirs", headers=bearer("pk_live_rw"))
        assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")


async def test_suppress_takes_the_domain_or_else_the_emails() -> None:
    parse = suppression_store.parse
    assert lead_edits._entries("smile.com.au", ["info@smile.com.au"]) == [parse("smile.com.au")]
    assert lead_edits._entries(None, ["Info@Gmail.com", "not an email"]) == [parse("info@gmail.com")]
    # A domain shared by many businesses cannot be suppressed as a whole: the addresses are.
    assert lead_edits._entries("facebook.com", ["shop@facebook.com"]) == [parse("shop@facebook.com")]
    assert lead_edits._entries(None, None) == []


# The CSV export


async def test_csv_rows_have_the_v1_columns_and_no_live_formulas() -> None:
    assert exports_csv.COLUMNS[-6:] == ["sources", "data_tags", *['mail_provider', 'mail_spf', 'mail_dmarc', 'mail_sender']] and exports_csv.COLUMNS[0] == "name"
    contacts = [
        contact_row("email", "info@smile.com.au", "overture", confirmed_on_site=True, mx=True, verification="ok"),
        contact_row("email", "=cmd@smile.com.au", "site_crawl", page_url="https://smile.com.au/contact", mx=None),
        contact_row("phone", "+61255509094"),
    ]
    lead = lead_of(lead_row(name="=HYPERLINK(\"http://x\")", outreach_opener="-2+3", icp_reasons=["@big", "family"]), contacts, [source_row()], [])
    row = exports_csv.row_of(lead)
    assert row["name"] == "'=HYPERLINK(\"http://x\")" and row["outreach_opener"] == "'-2+3" and row["icp_reasons"] == "'@big; family"
    assert row["phones"] == "'+61255509094" and row["lat"] == 30.417645 and row["icp_score"] == 82
    assert (row["emails"], row["email_mx"], row["email_verified"]) == ("info@smile.com.au; =cmd@smile.com.au", "yes; unknown", "ok; unknown")
    assert row["email_sources"] == "overture+site; https://smile.com.au/contact" and row["email_fetched"] == "2026-10-04; 2026-10-04"
    assert (row["sources"], row["data_tags"]) == ("overture", "")
    parsed = list(csv.DictReader(io.StringIO(exports_csv.encode([], header=True) + exports_csv.encode([row]))))
    assert list(parsed[0]) == exports_csv.COLUMNS and parsed[0]["id"] == "lead_01"
    assert exports_csv.safe_cell(-3) == -3 and exports_csv.safe_cell("plain") == "plain"


async def test_csv_export_streams_batches_and_refuses_too_many_rows(monkeypatch) -> None:
    fakes = Fakes(export_sync_rows=5)
    rows = [lead_row(f"lead_{number:02d}", sort_key=0.9, name=f"Clinic {number}") for number in range(5)]
    stub_leads(monkeypatch, rows)
    stub_search_storage(monkeypatch, {"srch_done": search_row(id="srch_done", status="done", found_count=5)})
    monkeypatch.setattr(exports_csv, "BATCH", 2)
    async with fakes.client() as client:
        answer = await client.get(f"{V2}/searches/srch_done/export.csv", headers=bearer("pk_live_ro"))
        assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/csv")
        assert answer.headers["Content-Disposition"] == 'attachment; filename="prospektor-srch_done.csv"'
        parsed = list(csv.DictReader(io.StringIO(answer.text)))
        assert sorted(row["name"] for row in parsed) == [f"Clinic {number}" for number in range(5)]
        rows.append(lead_row("lead_06"))
        large = await client.get(f"{V2}/searches/srch_done/export.csv", headers=bearer("pk_live_ro"))
        assert (large.status_code, error_of(large)["code"]) == (422, "export_too_large")


# From here on: a real Postgres, as the `prospektor_api` role. Skipped without PROSPEKTOR_TEST_DATABASE_URL.


def clinic(number: int, tag: str, **fields: Any):
    """A lead on a domain of its own; confidences repeat, so pages meet ties on the sort value."""
    domain = f"clinic{number}{tag}.com.au"
    defaults = dict(
        name=f"Clinic {number:03d} {tag}", lat=-33.0 - number * 0.01, lng=151.0, website=f"http://{domain}/",
        domain=domain, confidence=round(0.6 + (number % 5) * 0.05, 2), phones=[Contact(value=f"+6125550{number:04d}", fetched="2026-09-23")],
        emails=[Contact(value=f"info@{domain}", kind="generic", fetched="2026-09-23")],
    )  # fmt: skip
    return dataset_lead(f"{tag}-{number}", **defaults | fields)


async def store(api: Api, tenant, search_id: str, leads: list) -> list[str]:
    async with api.owner() as session, session.begin():
        return await PgLeads(session, tenant.org_id).add(search_id, leads)


async def running_search(api: Api, client, tenant, leads: list, **body: Any) -> tuple[str, list[str]]:
    """A search as it is right after discovery: running, with its leads stored."""
    search_id = (await api.submit(client, tenant, limit=100, **body))["id"]
    lead_ids = await store(api, tenant, search_id, leads)
    await api.become(search_id, "running", stage="processing", found_count=len(leads), lead_count=len(leads))
    return search_id, lead_ids


async def walk(client, url: str, headers: dict[str, str], limit: int) -> list[dict[str, Any]]:
    seen, cursor = [], None
    separator = "&" if "?" in url else "?"
    while True:
        answer = await client.get(f"{url}{separator}limit={limit}" + (f"&cursor={cursor}" if cursor else ""), headers=headers)
        assert answer.status_code == 200, answer.text
        page = answer.json()
        seen += page["data"]
        cursor = page["next_cursor"]
        if cursor is None:
            return seen


async def test_pg_leads_of_a_running_search_with_provenance_filters_and_sorts(api: Api) -> None:
    tag = secrets.token_hex(3)
    leads = [clinic(number, tag) for number in range(12)]
    leads[3] = clinic(3, tag, emails=[], website=None, domain=None)
    leads[4] = clinic(4, tag, phones=[])
    async with api.client() as client:
        queued = (await api.submit(client, api.a, limit=1))["id"]
        not_ready = await client.get(f"{V2}/searches/{queued}/leads", headers=api.a.headers)
        assert (not_ready.status_code, error_of(not_ready)["details"]) == (409, {"status": "queued"})
        search_id, lead_ids = await running_search(api, client, api.a, leads)
        base = f"{V2}/searches/{search_id}/leads"
        page = (await client.get(f"{base}?include_total=true", headers=bearer(api.a.reader_token))).json()
        assert (page["complete"], page["total"], len(page["data"]), page["next_cursor"]) == (False, 12, 12, None)
        confidences = [lead["confidence"] for lead in page["data"]]
        assert confidences == sorted(confidences, reverse=True)
        one = next(lead for lead in page["data"] if lead["name"].startswith("Clinic 000"))
        assert one["emails"] == [{
            "value": f"info@clinic0{tag}.com.au", "source": "overture", "page": None, "confirmed": False, "kind": "generic",
            "mx": None, "verification": None, "verified_at": None, "fetched_at": "2026-09-23T00:00:00Z", "key_owner": "platform",
        }]  # fmt: skip
        assert one["sources"][0]["source"] == "overture" and one["search_id"] == search_id and one["list_ids"] == []
        assert one["crawl_status"] is None and len(one["place_key"]) == 32

        async def names(query: str) -> list[str]:
            answer = await client.get(f"{base}?{query}", headers=api.a.headers)
            assert answer.status_code == 200, answer.text
            return [lead["name"][:10] for lead in answer.json()["data"]]

        assert await names("has_email=false") == ["Clinic 003"] == await names("has_website=false")
        assert await names("has_phone=false") == ["Clinic 004"]
        assert await names(f"q=clinic7{tag}") == ["Clinic 007"] and await names("q=CLINIC 011") == ["Clinic 011"]
        assert len(await names("verification=unverified")) == 11 and await names("verification=ok") == []
        assert await names("verified=true") == [] and len(await names("email_kind=generic")) == 11
        assert await names("min_score=0") == [] and len(await names("source=overture&country=au")) == 12
        assert await names("pushed_to=conn_x") == [] and len(await names("pushed_to=none")) == 12
        assert await names("created_before=2000-01-01T00:00:00Z") == [] and len(await names("created_after=2000-01-01T00:00:00")) == 12
        assert await names("sort=name") == sorted(await names("sort=-name")) == [f"Clinic {n:03d}" for n in range(12)]
        assert sorted(await names("sort=created_at")) == sorted(await names("sort=-score"))
        # Org-wide, and by id.
        everywhere = (await client.get(f"{V2}/leads?search_id={search_id}&has_phone=false", headers=api.a.headers)).json()
        assert [lead["id"] for lead in everywhere["data"]] == [lead_ids[4]] and everywhere["complete"] is None
        detail = (await client.get(f"{V2}/leads/{lead_ids[0]}", headers=api.a.headers)).json()
        assert detail["id"] == lead_ids[0] and detail["activity"] == {"searches": [], "lists": [], "pushes": []}
        # The same business found by a second search is its activity.
        second, _ = await running_search(api, client, api.a, [leads[0]], name="Again")
        detail = (await client.get(f"{V2}/leads/{lead_ids[0]}", headers=api.a.headers)).json()
        assert [(found["id"], found["name"]) for found in detail["activity"]["searches"]] == [(second, "Again")]
        await api.become(search_id, "done", stage="done")
        assert (await client.get(base, headers=api.a.headers)).json()["complete"] is True


async def test_pg_the_category_filter_includes_narrower_categories_and_reads_plain_words(api: Api) -> None:
    tag = secrets.token_hex(3)
    leads = [clinic(0, tag, category="dental_clinic"), clinic(1, tag, category="orthodontics"), clinic(2, tag, category="cafe")]
    async with api.client() as client:
        search_id, _ = await running_search(api, client, api.a, leads)

        async def names(category: str) -> list[str]:
            answer = await client.get(f"{V2}/searches/{search_id}/leads?category={category}&sort=name", headers=api.a.headers)
            assert answer.status_code == 200, answer.text
            return [lead["name"][:10] for lead in answer.json()["data"]]

        dentists = ["Clinic 000", "Clinic 001"]
        assert await names("dental_clinic") == dentists == await names("Dentists")
        assert await names("health_care") == dentists
        assert await names("cafe,orthodontics") == ["Clinic 001", "Clinic 002"]
        assert await names("zeppelin hangar") == []


async def test_pg_scored_leads_sort_first_and_unscored_last_in_both_directions(api: Api) -> None:
    tag = secrets.token_hex(3)
    scored = {0: 90, 1: 40, 2: None, 3: 70, 4: None}
    leads = [clinic(number, tag, icp_score=score) for number, score in scored.items()]
    async with api.client() as client:
        search_id, _ = await running_search(api, client, api.a, leads, icp="family practices")
        default = await walk(client, f"{V2}/searches/{search_id}/leads", api.a.headers, 2)
        assert [lead["icp_score"] for lead in default] == [90, 70, 40, None, None]
        ascending = await walk(client, f"{V2}/searches/{search_id}/leads?sort=score", api.a.headers, 2)
        assert [lead["icp_score"] for lead in ascending] == [40, 70, 90, None, None]
        at_least = (await client.get(f"{V2}/searches/{search_id}/leads?min_score=50&max_score=80", headers=api.a.headers)).json()
        assert [lead["icp_score"] for lead in at_least["data"]] == [70]


WRITER_BATCHES = 40


@pytest.mark.parametrize("sort", ["-confidence", "confidence", "name", "-created_at"])
async def test_pg_pages_stay_stable_while_a_writer_adds_leads_and_contacts(api: Api, sort: str) -> None:
    tag = secrets.token_hex(3)
    original = [clinic(number, tag) for number in range(60)]
    async with api.client() as client:
        search_id, original_ids = await running_search(api, client, api.a, original)
        stop = asyncio.Event()
        added: list[str] = []

        async def writer() -> None:
            """A worker's part, on sessions of its own: new leads, and contacts filled in on the old ones."""
            # Bounded: a writer that outruns the readers for ever makes a walk that never ends, in any keyset order.
            number = 1000
            while not stop.is_set() and number < 1000 + 5 * WRITER_BATCHES:
                batch = [clinic(number + offset, tag) for offset in range(5)]
                added.extend(await store(api, api.a, search_id, batch))
                async with api.owner() as session, session.begin():
                    crawled = Contact(value=f"desk{number}@clinic{number % 60}{tag}.com.au", source="crawl", kind="generic")
                    await PgLeads(session, api.a.org_id).set_contacts(
                        search_id, original_ids[number % 60], phones=[], emails=[crawled], crawl_status="ok", site_text=None
                    )
                number += 5
                await asyncio.sleep(0)

        writing = asyncio.create_task(writer())
        try:
            # Two readers at once, each on the sessions its own requests open.
            walks = await asyncio.gather(
                *(walk(client, f"{V2}/searches/{search_id}/leads?sort={sort}", api.a.headers, 7) for _ in range(2))
            )
        finally:
            stop.set()
            await writing
    assert added, "the writer must have run while the pages were read"
    for seen in walks:
        seen_ids = [lead["id"] for lead in seen]
        # No lead twice, and none of the leads that were there from the start is skipped.
        assert len(seen_ids) == len(set(seen_ids))
        assert set(original_ids) <= set(seen_ids)
        assert set(seen_ids) <= set(original_ids) | set(added)


async def test_pg_a_query_for_one_search_touches_one_partition(api: Api) -> None:
    async with api.client() as client:
        search_id, _ = await running_search(api, client, api.a, [clinic(1, secrets.token_hex(3))])
    created_at = (await api.sql("SELECT created_at FROM searches WHERE id = :id", id=search_id))[0].created_at
    wanted = LeadFilter(search_id=search_id)

    async def partitions(id_range) -> set[str]:
        query = select(LEADS).where(*lead_reads.conditions(api.a.org_id, wanted, id_range))
        compiled = str(query.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        plan = "\n".join(row[0] for row in await api.sql(f"EXPLAIN {compiled}"))
        return set(re.findall(r"\bon (leads_(?:\d{4}_\d{2}|default))\b", plan))

    assert len(await partitions(lead_reads.search_id_range(created_at))) == 1
    # Without the id range the same query probes every month.
    assert len(await partitions(None)) > 1


async def test_pg_suppression_applies_to_leads_stored_before_the_entry(api: Api) -> None:
    from prospektor.core.suppression import _hash

    tag = secrets.token_hex(3)
    leads = [clinic(number, tag) for number in range(3)]
    leads[1] = clinic(1, tag, emails=[Contact(value=f"owner{tag}@gmail.com", kind="personal", fetched="2026-09-23")])
    async with api.client() as client:
        search_id, lead_ids = await running_search(api, client, api.a, leads, include_personal=True)
        other, other_ids = await running_search(api, client, api.b, leads, include_personal=True)

        async def suppress(org_id: str | None, kind: str, value: str) -> None:
            await api.sql(
                "INSERT INTO suppression_entries (org_id, kind, value_hash, source) VALUES (:org, :kind, :hash, :source)",
                org=org_id, kind=kind, hash=bytes.fromhex(_hash(value)), source="manual" if org_id else "operator",
            )  # fmt: skip

        await suppress(api.a.org_id, "domain", f"clinic0{tag}.com.au")
        await suppress(api.a.org_id, "email", f"owner{tag}@gmail.com")
        page = (await client.get(f"{V2}/searches/{search_id}/leads?sort=name", headers=api.a.headers)).json()["data"]
        # The lead on the suppressed site is omitted; the suppressed address is gone from the lead that keeps its site.
        assert [lead["id"] for lead in page] == lead_ids[1:]
        assert page[0]["emails"] == [] and page[0]["phones"] and page[1]["emails"]
        assert (await client.get(f"{V2}/leads/{lead_ids[0]}", headers=api.a.headers)).status_code == 404
        # Another org's list does not apply; the global list does.
        theirs = (await client.get(f"{V2}/searches/{other}/leads?sort=name", headers=api.b.headers)).json()["data"]
        assert [lead["id"] for lead in theirs] == other_ids and theirs[1]["emails"]
        await suppress(None, "domain", f"clinic2{tag}.com.au")
        theirs = (await client.get(f"{V2}/searches/{other}/leads?sort=name", headers=api.b.headers)).json()["data"]
        assert [lead["id"] for lead in theirs] == other_ids[:2]


async def test_pg_another_orgs_leads_are_404_or_absent_on_every_route(api: Api) -> None:
    tag = secrets.token_hex(3)
    async with api.client() as client:
        search_id, lead_ids = await running_search(api, client, api.a, [clinic(number, tag) for number in range(3)])
        theirs = lead_ids[0]
        for method, path in (("GET", f"/leads/{theirs}"), ("DELETE", f"/leads/{theirs}"), ("GET", f"/searches/{search_id}/leads")):
            answer = await client.request(method, f"{V2}{path}", headers=api.b.headers)
            assert (answer.status_code, error_of(answer)["code"]) == (404, "not_found"), (method, path)
        assert (await client.get(f"{V2}/leads?search_id={search_id}", headers=api.b.headers)).json()["data"] == []
        assert (await client.get(f"{V2}/leads", headers=api.b.headers)).json()["data"] == []
        for action in ("delete", "suppress"):
            bulk = await client.post(f"{V2}/leads/bulk", headers=api.b.headers, json={"action": action, "selection": {"ids": lead_ids}})
            assert bulk.json() == {"matched": 0, "affected": 0}
        everything = await client.post(f"{V2}/leads/bulk", headers=api.b.headers, json={"action": "delete", "selection": {"filter": {}}})
        assert everything.json() == {"matched": 0, "affected": 0}
        mine = (await client.get(f"{V2}/searches/{search_id}/leads", headers=api.a.headers)).json()
        assert len(mine["data"]) == 3
    assert await api.sql("SELECT 1 FROM suppression_entries WHERE org_id = :org", org=api.b.org_id) == []


async def test_pg_delete_and_bulk_actions_keep_the_counts_right(api: Api) -> None:
    tag = secrets.token_hex(3)
    list_id, their_list = ids.new_id("list"), ids.new_id("list")
    await api.sql("INSERT INTO lists (id, org_id, name) VALUES (:id, :org, :name)", id=list_id, org=api.a.org_id, name=f"Shortlist {tag}")
    await api.sql("INSERT INTO lists (id, org_id, name) VALUES (:id, :org, :name)", id=their_list, org=api.b.org_id, name=f"Theirs {tag}")

    async def list_count() -> tuple[int, int]:
        stored = (await api.sql("SELECT lead_count FROM lists WHERE id = :id", id=list_id))[0].lead_count
        real = len(await api.sql("SELECT 1 FROM list_leads WHERE list_id = :id", id=list_id))
        return stored, real

    async with api.client() as client:
        search_id, lead_ids = await running_search(api, client, api.a, [clinic(number, tag) for number in range(8)])
        selection = {"ids": lead_ids[:5]}

        async def bulk(action: str, chosen: dict, **more: Any):
            return await client.post(f"{V2}/leads/bulk", headers=api.a.headers, json={"action": action, "selection": chosen} | more)

        # Ten at once: each lead joins the list once and the count is exact.
        adds = await asyncio.gather(*(bulk("add_to_list", selection, list_id=list_id) for _ in range(10)))
        assert all(answer.status_code == 200 and answer.json()["matched"] == 5 for answer in adds)
        assert sum(answer.json()["affected"] for answer in adds) == 5 and await list_count() == (5, 5)
        foreign = await bulk("add_to_list", selection, list_id=their_list)
        assert (foreign.status_code, error_of(foreign)["code"]) == (404, "not_found")
        in_list = (await client.get(f"{V2}/leads?list_id={list_id}", headers=api.a.headers)).json()["data"]
        assert {lead["id"] for lead in in_list} == set(lead_ids[:5]) and in_list[0]["list_ids"] == [list_id]
        detail = (await client.get(f"{V2}/leads/{lead_ids[0]}", headers=api.a.headers)).json()
        assert detail["activity"]["lists"] == [{"id": list_id, "name": f"Shortlist {tag}"}]

        removed = (await bulk("remove_from_list", {"ids": lead_ids[:1]}, list_id=list_id)).json()
        assert removed == {"matched": 1, "affected": 1} and await list_count() == (4, 4)
        assert (await bulk("remove_from_list", {"ids": lead_ids[:1]}, list_id=list_id)).json()["affected"] == 0

        # Deleting a lead that is in a list, alone and in bulk, at the same time as another delete of it.
        deletes = await asyncio.gather(*(client.delete(f"{V2}/leads/{lead_ids[1]}", headers=api.a.headers) for _ in range(5)))
        assert sorted(answer.status_code for answer in deletes) == [204] + [404] * 4
        assert await list_count() == (3, 3)
        swept = (await bulk("delete", {"filter": {"search_id": search_id}, "exclude_ids": lead_ids[5:]})).json()
        assert swept == {"matched": 4, "affected": 4} and await list_count() == (0, 0)
        left = await api.sql("SELECT id FROM leads WHERE search_id = :id", id=search_id)
        assert {row.id for row in left} == set(lead_ids[5:])
        assert await api.sql("SELECT 1 FROM lead_contacts WHERE lead_id = :id", id=lead_ids[1]) == []
        assert (await api.sql("SELECT lead_count FROM searches WHERE id = :id", id=search_id))[0].lead_count == 3

        suppressed = (await bulk("suppress", {"ids": lead_ids[5:7]}, reason="asked")).json()
        assert suppressed == {"matched": 2, "affected": 2}
        assert (await bulk("suppress", {"ids": lead_ids[5:7]})).json()["affected"] == 0
        entries = await api.sql("SELECT kind, source, source_ref, reason FROM suppression_entries WHERE org_id = :org", org=api.a.org_id)
        assert sorted(tuple(row) for row in entries) == sorted(("domain", "lead_action", lead_id, "asked") for lead_id in lead_ids[5:7])
        # Their own sites are now suppressed, so the two leads leave the page.
        page = (await client.get(f"{V2}/searches/{search_id}/leads", headers=api.a.headers)).json()["data"]
        assert [lead["id"] for lead in page] == [lead_ids[7]]


async def test_pg_deleting_a_search_takes_its_leads_and_corrects_the_lists(api: Api) -> None:
    tag = secrets.token_hex(3)
    list_id = ids.new_id("list")
    await api.sql("INSERT INTO lists (id, org_id, name) VALUES (:id, :org, :name)", id=list_id, org=api.a.org_id, name=f"Keep {tag}")
    async with api.client() as client:
        search_id, lead_ids = await running_search(api, client, api.a, [clinic(number, tag) for number in range(4)])
        kept_search, kept_ids = await running_search(api, client, api.a, [clinic(number, tag) for number in range(10, 12)])
        added = await client.post(
            f"{V2}/leads/bulk", headers=api.a.headers,
            json={"action": "add_to_list", "selection": {"ids": [*lead_ids[:3], kept_ids[0]]}, "list_id": list_id},
        )  # fmt: skip
        assert added.json()["affected"] == 4
        await api.become(search_id, "done", stage="done")
        assert (await client.delete(f"{V2}/searches/{search_id}", headers=api.a.headers)).status_code == 204
        assert (await client.get(f"{V2}/leads/{lead_ids[0]}", headers=api.a.headers)).status_code == 404
        assert (await client.get(f"{V2}/leads/{kept_ids[0]}", headers=api.a.headers)).status_code == 200
    assert await api.sql("SELECT 1 FROM leads WHERE search_id = :id", id=search_id) == []
    assert await api.sql("SELECT 1 FROM lead_contacts WHERE search_id = :id", id=search_id) == []
    assert (await api.sql("SELECT lead_count FROM lists WHERE id = :id", id=list_id))[0].lead_count == 1


async def test_pg_csv_export_of_an_ended_search(api: Api) -> None:
    tag = secrets.token_hex(3)
    async with api.client() as client:
        search_id, lead_ids = await running_search(api, client, api.a, [clinic(number, tag) for number in range(5)])
        early = await client.get(f"{V2}/searches/{search_id}/export.csv", headers=api.a.headers)
        assert (early.status_code, error_of(early)["code"]) == (409, "search_not_ready")
        await api.become(search_id, "done", stage="done")
        answer = await client.get(f"{V2}/searches/{search_id}/export.csv?has_email=true", headers=bearer(api.a.reader_token))
    assert answer.status_code == 200, answer.text
    parsed = list(csv.DictReader(io.StringIO(answer.text)))
    assert list(parsed[0]) == exports_csv.COLUMNS and {row["id"] for row in parsed} == set(lead_ids)
    assert all(row["email_sources"] == "overture" and row["sources"] == "overture" for row in parsed)
    assert all(row["phones"].startswith("'+61") for row in parsed)
