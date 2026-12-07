"""Lists through `create_app()`: the contract, tenancy and the races on membership.

The HTTP tests need `PROSPEKTOR_TEST_DATABASE_URL`; the schema and access-matrix tests run anywhere.
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from api_v2_fixtures import (  # noqa: F401  (`stack` is a fixture)
    FAKE_MEMBER,
    KEY_A,
    KEY_A_READ,
    KEY_B,
    Stack,
    bare_app,
    close_stack,
    error_code,
    lead,
    open_stack,
    reference_access,
    route_access,
    stack,
    wired,
)
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from prospektor.interfaces.api_v2.deps import Access
from prospektor.interfaces.api_v2.policy import resolve
from prospektor.interfaces.api_v2.schemas.lists import ListCreate, Members
from prospektor.storage import lists as list_store
from prospektor.storage.lead_selection import LeadFilter, Selection, matching_ids

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 10, 4, tzinfo=UTC)


# No services


async def test_list_routes_declare_the_access_the_reference_gives_them() -> None:
    declared = route_access(bare_app(), "/lists")
    assert declared == reference_access("Lists")
    assert len(declared) == 7
    assert declared["POST", "/lists/{}/leads"] == Access(role="member", scope="write")


async def test_membership_routes_are_in_the_bulk_class_and_create_honours_idempotency_keys() -> None:
    app = bare_app()

    def policy(method: str, path: str):
        return resolve({"app": app, "method": method, "path": f"/api/v2{path}"})

    assert policy("POST", "/lists/list_1/leads").rate_class == "bulk"
    assert policy("POST", "/lists/list_1/leads/remove").rate_class == "bulk"
    assert policy("POST", "/lists").policy.idempotent
    assert policy("GET", "/lists").rate_class == "read"


async def test_a_selection_names_leads_in_exactly_one_way() -> None:
    assert Selection(ids=["lead_1"]).ids == ["lead_1"]
    assert Selection(filter=LeadFilter(has_email=True), exclude_ids=["lead_2"]).exclude_ids == ["lead_2"]
    for wrong in ({}, {"ids": []}, {"ids": ["a"], "filter": {}}, {"ids": ["a"], "exclude_ids": ["b"]}, {"other": 1}):
        with pytest.raises(ValidationError):
            Selection.model_validate(wrong)
    # A list's members are named by id or by filter; a whole search or list is an export's selection.
    with pytest.raises(ValidationError):
        Members.model_validate({"selection": {"search_id": "srch_1"}})
    with pytest.raises(ValidationError):
        ListCreate.model_validate({"name": "   "})
    with pytest.raises(ValidationError):
        ListCreate.model_validate({"name": "x", "colour": "red"})


async def test_every_selection_statement_names_the_org() -> None:
    for selection in (
        Selection(ids=["lead_1"]),
        Selection(search_id="srch_1"),
        Selection(list_id="list_1"),
        Selection(filter=LeadFilter(q="smile", list_id="list_1"), exclude_ids=["lead_2"]),
    ):
        sql = str(matching_ids("org_a", selection).compile(dialect=postgresql.dialect()))
        assert "leads.org_id =" in sql


async def test_storage_outcomes_become_the_references_errors(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = wired(tmp_path)
    row = SimpleNamespace(
        id="list_1", name="L", description=None, lead_count=3, created_by_user_id="usr_m", created_at=NOW, updated_at=NOW
    )
    asked: list[tuple] = []

    async def create(session, org_id, *, name, description, user_id):
        asked.append((org_id, name, user_id))
        if name == "Taken":
            raise list_store.NameTaken
        return row

    async def add_leads(session, org_id, list_id, selection, *, user_id, limit):
        asked.append((org_id, list_id, limit))
        if list_id == "list_big":
            raise list_store.TooManySelected(limit)
        return list_store.Changed(matched=2, affected=1) if list_id == "list_1" else None

    monkeypatch.setattr(list_store, "create", create)
    monkeypatch.setattr(list_store, "add_leads", add_leads)
    body = {"selection": {"ids": ["lead_1", "lead_2"]}}
    async with app.client() as client:
        created = await client.post("/api/v2/lists", headers=app.session_headers(FAKE_MEMBER), json={"name": " L "})
        taken = await client.post("/api/v2/lists", headers=KEY_A, json={"name": "Taken"})
        added = await client.post("/api/v2/lists/list_1/leads", headers=KEY_A, json=body)
        too_many = await client.post("/api/v2/lists/list_big/leads", headers=KEY_A, json=body)
        missing = await client.post("/api/v2/lists/list_other/leads", headers=KEY_B, json=body)
        read_only = await client.post("/api/v2/lists/list_1/leads", headers=KEY_A_READ, json=body)
        anonymous = await client.get("/api/v2/lists")

    assert created.status_code == 201
    assert created.json()["description"] == "" and created.json()["created_by"] == "usr_m"
    assert error_code(taken) == (409, "conflict")
    assert added.json() == {"matched": 2, "affected": 1}
    assert error_code(too_many) == (422, "selection_too_large")
    assert error_code(missing) == (404, "not_found")
    assert error_code(read_only) == (403, "insufficient_scope")
    assert error_code(anonymous) == (401, "unauthenticated")
    # The org is the caller's, the cap is the setting, and a key has no user to record.
    assert asked == [
        ("org_a", "L", "usr_m"), ("org_a", "Taken", None), ("org_a", "list_1", 10_000), ("org_a", "list_big", 10_000),
        ("org_b", "list_other", 10_000),
    ]  # fmt: skip
    # Only the two requests that succeeded committed anything.
    assert app.sessions.log.count("commit") == 2


# Postgres


async def test_create_read_rename_and_delete(stack: Stack) -> None:
    async with stack.client() as client:
        created = await client.post("/api/v2/lists", headers=KEY_A, json={"name": " Sydney dentists ", "description": "d"})
        same_name = await client.post("/api/v2/lists", headers=KEY_A, json={"name": "SYDNEY DENTISTS"})
        other = await client.post("/api/v2/lists", headers=stack.session_headers(stack.member), json={"name": "Other"})
        list_id = created.json()["id"]
        read = await client.get(f"/api/v2/lists/{list_id}", headers=KEY_A_READ)
        renamed = await client.patch(f"/api/v2/lists/{list_id}", headers=KEY_A, json={"name": "Dentists"})
        clash = await client.patch(f"/api/v2/lists/{list_id}", headers=KEY_A, json={"name": "other"})
        after_clash = await client.patch(f"/api/v2/lists/{list_id}", headers=KEY_A, json={"description": "kept"})
        read_only = await client.post("/api/v2/lists", headers=KEY_A_READ, json={"name": "No"})
        unknown_field = await client.post("/api/v2/lists", headers=KEY_A, json={"name": "x", "colour": "red"})
        deleted = await client.delete(f"/api/v2/lists/{list_id}", headers=KEY_A)
        gone = await client.get(f"/api/v2/lists/{list_id}", headers=KEY_A)
        again = await client.delete(f"/api/v2/lists/{list_id}", headers=KEY_A)
        reused = await client.post("/api/v2/lists", headers=KEY_A, json={"name": "Dentists"})

    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"id", "name", "description", "lead_count", "created_by", "created_at", "updated_at"}
    assert (body["name"], body["description"], body["lead_count"], body["created_by"]) == ("Sydney dentists", "d", 0, None)
    assert body["id"].startswith("list_")
    assert error_code(same_name) == (409, "conflict")
    assert other.json()["created_by"] == stack.member.user_id
    assert read.json() == body
    assert renamed.json()["name"] == "Dentists"
    assert error_code(clash) == (409, "conflict")
    assert (after_clash.status_code, after_clash.json()["description"]) == (200, "kept")
    assert error_code(read_only) == (403, "insufficient_scope")
    assert error_code(unknown_field) == (422, "validation_failed")
    assert deleted.status_code == 204
    assert error_code(gone) == (404, "not_found")
    assert error_code(again) == (404, "not_found")
    assert reused.status_code == 201


async def test_lists_page_by_cursor_most_recently_changed_first(stack: Stack) -> None:
    async with stack.client() as client:
        for name in ("alpha", "beta", "gamma"):
            assert (await client.post("/api/v2/lists", headers=KEY_A, json={"name": name})).status_code == 201
        first = await client.get("/api/v2/lists?limit=2", headers=KEY_A)
        second = await client.get(f"/api/v2/lists?limit=2&cursor={first.json()['next_cursor']}", headers=KEY_A)
        searched = await client.get("/api/v2/lists?q=ALP", headers=KEY_A)
        moved = await client.get(f"/api/v2/lists?q=x&cursor={first.json()['next_cursor']}", headers=KEY_A)
        other_org = await client.get("/api/v2/lists", headers=KEY_B)

    assert [item["name"] for item in first.json()["data"]] == ["gamma", "beta"]
    assert [item["name"] for item in second.json()["data"]] == ["alpha"]
    assert second.json()["next_cursor"] is None
    assert [item["name"] for item in searched.json()["data"]] == ["alpha"]
    assert error_code(moved) == (422, "validation_failed")
    assert other_org.json() == {"data": [], "next_cursor": None, "total": None}


async def test_add_and_remove_leads_by_ids_and_by_filter(stack: Stack) -> None:
    leads = [lead("r1", "One", emails=("a@one.example",)), lead("r2", "Two"), lead("r3", "Three")]
    search_id, lead_ids = await stack.seed_search(stack.org_a, leads)
    async with stack.client() as client:
        list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "L"})).json()["id"]
        url = f"/api/v2/lists/{list_id}/leads"
        by_ids = await client.post(url, headers=KEY_A, json={"selection": {"ids": [lead_ids[0], "lead_unknown"]}})
        again = await client.post(url, headers=KEY_A, json={"selection": {"ids": [lead_ids[0]]}})
        everything = {"filter": {"search_id": search_id}, "exclude_ids": [lead_ids[2]]}
        by_filter = await client.post(url, headers=KEY_A, json={"selection": everything})
        counted = await client.get(f"/api/v2/lists/{list_id}", headers=KEY_A)
        removed = await client.post(f"{url}/remove", headers=KEY_A, json={"selection": {"filter": {"has_email": True}}})
        after = await client.get(f"/api/v2/lists/{list_id}", headers=KEY_A)
        missing = await client.post("/api/v2/lists/list_nope/leads", headers=KEY_A, json={"selection": {"ids": ["x"]}})
        not_a_selection = await client.post(url, headers=KEY_A, json={"selection": {"search_id": search_id}})

    assert by_ids.json() == {"matched": 1, "affected": 1}
    assert again.json() == {"matched": 1, "affected": 0}
    assert by_filter.json() == {"matched": 2, "affected": 1}
    assert counted.json()["lead_count"] == 2
    assert removed.json() == {"matched": 1, "affected": 1}
    assert after.json()["lead_count"] == 1
    assert error_code(missing) == (404, "not_found")
    assert error_code(not_a_selection) == (422, "validation_failed")
    members = await stack.scalar("SELECT array_agg(lead_id::text) FROM list_leads WHERE list_id = :id", id=list_id)
    assert members == [lead_ids[1]]


async def test_a_selection_over_the_cap_is_refused_and_adds_nothing(pk_migrated_database_url: str, tmp_path) -> None:
    capped = await open_stack(pk_migrated_database_url, tmp_path / "objects", bulk_selection_max=2)
    try:
        search_id, lead_ids = await capped.seed_search(capped.org_a, [lead(f"r{n}") for n in range(3)])
        async with capped.client() as client:
            list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "L"})).json()["id"]
            url = f"/api/v2/lists/{list_id}/leads"
            too_many = await client.post(url, headers=KEY_A, json={"selection": {"filter": {"search_id": search_id}}})
            at_the_cap = await client.post(url, headers=KEY_A, json={"selection": {"ids": lead_ids[:2]}})
        assert error_code(too_many) == (422, "selection_too_large")
        assert too_many.json()["error"]["details"] == {"max": 2}
        assert at_the_cap.json() == {"matched": 2, "affected": 2}
    finally:
        await close_stack(capped)


async def test_concurrent_adds_of_the_same_leads_leave_no_duplicates(stack: Stack) -> None:
    _, lead_ids = await stack.seed_search(stack.org_a, [lead(f"r{n}") for n in range(20)])
    async with stack.client() as client:
        list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "L"})).json()["id"]
        url = f"/api/v2/lists/{list_id}/leads"
        # Each request runs on its own session and transaction; halves overlap so both orders are met.
        bodies = [{"selection": {"ids": lead_ids}}, {"selection": {"ids": lead_ids[::-1][:12]}}] * 4
        answers = await asyncio.gather(*(client.post(url, headers=KEY_A, json=body) for body in bodies))
        counted = await client.get(f"/api/v2/lists/{list_id}", headers=KEY_A)

    assert {answer.status_code for answer in answers} == {200}
    assert sum(answer.json()["affected"] for answer in answers) == 20
    assert await stack.scalar("SELECT count(*) FROM list_leads WHERE list_id = :id", id=list_id) == 20
    assert await stack.scalar("SELECT count(DISTINCT lead_id) FROM list_leads WHERE list_id = :id", id=list_id) == 20
    assert counted.json()["lead_count"] == 20


async def test_concurrent_creates_of_one_name_make_one_list(stack: Stack) -> None:
    async with stack.client() as client:
        answers = await asyncio.gather(
            *(client.post("/api/v2/lists", headers=KEY_A, json={"name": name}) for name in ("Race", "race", "RACE") * 2)
        )
    assert sorted(answer.status_code for answer in answers) == [201, 409, 409, 409, 409, 409]
    live = await stack.scalar("SELECT count(*) FROM lists WHERE org_id = :org AND lower(name) = 'race'", org=stack.org_a)
    assert live == 1


async def test_adding_while_the_list_is_deleted_leaves_no_orphan_members(stack: Stack) -> None:
    _, lead_ids = await stack.seed_search(stack.org_a, [lead(f"r{n}") for n in range(5)])
    async with stack.client() as client:
        list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "L"})).json()["id"]
        add = client.post(f"/api/v2/lists/{list_id}/leads", headers=KEY_A, json={"selection": {"ids": lead_ids}})
        answers = await asyncio.gather(add, client.delete(f"/api/v2/lists/{list_id}", headers=KEY_A))
    assert answers[1].status_code == 204
    assert answers[0].status_code in (200, 404)
    assert await stack.scalar("SELECT count(*) FROM list_leads WHERE list_id = :id", id=list_id) == 0


async def test_another_organisation_cannot_see_or_change_a_list_or_take_its_leads(stack: Stack) -> None:
    _, lead_ids = await stack.seed_search(stack.org_a, [lead("r1"), lead("r2")])
    async with stack.client() as client:
        list_a = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "Mine"})).json()["id"]
        await client.post(f"/api/v2/lists/{list_a}/leads", headers=KEY_A, json={"selection": {"ids": lead_ids}})
        list_b = (await client.post("/api/v2/lists", headers=KEY_B, json={"name": "Mine"})).json()["id"]
        refused = [
            await client.get(f"/api/v2/lists/{list_a}", headers=KEY_B),
            await client.patch(f"/api/v2/lists/{list_a}", headers=KEY_B, json={"name": "Taken"}),
            await client.delete(f"/api/v2/lists/{list_a}", headers=KEY_B),
            await client.post(f"/api/v2/lists/{list_a}/leads", headers=KEY_B, json={"selection": {"ids": lead_ids}}),
            await client.post(f"/api/v2/lists/{list_a}/leads/remove", headers=KEY_B, json={"selection": {"ids": lead_ids}}),
        ]
        # Org A's lead ids, or a filter naming org A's list, select nothing for org B.
        stolen = await client.post(f"/api/v2/lists/{list_b}/leads", headers=KEY_B, json={"selection": {"ids": lead_ids}})
        copied = await client.post(
            f"/api/v2/lists/{list_b}/leads", headers=KEY_B, json={"selection": {"filter": {"list_id": list_a}}}
        )
        untouched = await client.get(f"/api/v2/lists/{list_a}", headers=KEY_A)

    assert [error_code(answer) for answer in refused] == [(404, "not_found")] * 5
    assert stolen.json() == {"matched": 0, "affected": 0}
    assert copied.json() == {"matched": 0, "affected": 0}
    assert (untouched.json()["name"], untouched.json()["lead_count"]) == ("Mine", 2)
