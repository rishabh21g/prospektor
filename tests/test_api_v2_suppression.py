"""Suppression through `create_app()`: the org's list, output filtering, the public removal request.

The HTTP tests need `PROSPEKTOR_TEST_DATABASE_URL`; matching, file parsing and the access matrix run anywhere.
"""

import asyncio
import logging
import re

import pytest
from api_v2_fixtures import (  # noqa: F401  (`stack` is a fixture)
    FAKE_ADMIN,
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

from prospektor.core.models import Contact, Lead
from prospektor.core.suppression import Suppression
from prospektor.core.suppression_file import NotText, TooManyRows, ValueFile
from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.deps import Access
from prospektor.interfaces.api_v2.policy import resolve
from prospektor.interfaces.api_v2.routers import suppression as router_module
from prospektor.storage import exports as export_store
from prospektor.storage import suppression_store as store
from prospektor.storage.lead_selection import Selection
from prospektor.storage.suppression import LoadedSuppression
from prospektor.workers.scheduler_jobs import JobMessage

pytestmark = pytest.mark.asyncio


def loaded(*values: str) -> LoadedSuppression:
    return LoadedSuppression({(kind, digest.hex()) for kind, digest in map(store.parse, values)})


# No services


async def test_suppression_routes_declare_the_access_the_reference_gives_them() -> None:
    declared = route_access(bare_app(), "/suppression", "/public/removal-requests")
    assert declared == reference_access("Suppression")
    assert len(declared) == 7
    assert declared["DELETE", "/suppression/{}"] == Access(role="admin")
    assert declared["POST", "/suppression/import"].session_only
    assert declared["POST", "/public/removal-requests"] is None


async def test_rate_classes_and_the_upload_body_limit() -> None:
    app = bare_app()

    def policy(method: str, path: str):
        return resolve({"app": app, "method": method, "path": f"/api/v2{path}"})

    assert {policy("POST", path).rate_class for path in ("/suppression", "/suppression/check", "/suppression/import")} == {"bulk"}
    assert policy("POST", "/suppression/import").policy.upload
    assert not policy("POST", "/suppression").policy.upload
    assert policy("POST", "/public/removal-requests").rate_class == "public"
    assert policy("POST", "/public/removal-requests/confirm").rate_class == "public"


async def test_the_stored_hash_is_v1s(tmp_path) -> None:
    v1 = Suppression(tmp_path)
    v1.add("Info@Smile.com.au")
    v1.add("https://www.smile.com.au/contact")
    assert {(kind, digest.hex()) for kind, digest in map(store.parse, ("info@smile.com.au", "smile.com.au"))} == set(v1.entries())
    with pytest.raises(ValueError, match="shared by many"):
        store.parse("facebook.com")
    with pytest.raises(ValueError):
        store.parse("not a value")


async def test_suppression_is_applied_to_stored_leads_as_v1_matches() -> None:
    def stored(record: str, website: str | None, *emails: str) -> Lead:
        return Lead(id=record, name=record, lat=0, lng=0, website=website, emails=[Contact(value=e) for e in emails])

    leads = [
        stored("kept", "https://kept-test.com", "info@kept-test.com", "jo@gone-test.com", "x@mail.blocked-test.com"),
        stored("site", "https://www.shop.blocked-test.com/contact", "hello@elsewhere-test.com"),
        stored("clean", None, "ok@fine-test.com"),
    ]
    visible = store.apply_suppression(leads, loaded("jo@gone-test.com", "blocked-test.com"))

    # A domain entry removes the lead whose site is on it or under it, and every address at it.
    assert [item.id for item in visible] == ["kept", "clean"]
    assert [email.value for email in visible[0].emails] == ["info@kept-test.com"]
    assert visible[1] is leads[2]
    assert [email.value for email in leads[0].emails][1] == "jo@gone-test.com"  # the input is not changed
    assert store.apply_suppression(leads, loaded()) == leads


async def test_an_import_file_is_read_as_a_stream_of_lines() -> None:
    plain = ValueFile()
    for piece in (b"\xef\xbb\xbfinfo@smile.com.au\r\n# a comm", b"ent\n\nsmile.com.au\nnot a value\nINFO@smile.c", b"om.au"):
        plain.feed(piece)
    plain.close()
    assert plain.entries == set(map(store.parse, ("info@smile.com.au", "smile.com.au")))
    assert (plain.rows, plain.invalid_count) == (4, 1)
    assert (plain.invalid_sample[0].line, plain.invalid_sample[0].value) == (5, "not a value")

    with_columns = ValueFile()
    with_columns.feed(b'Name,Email,Domain\n"Smile, Dental",a@smile.com.au,smile.com.au\nOther,,other-test.com\n')
    with_columns.close()
    assert with_columns.entries == set(map(store.parse, ("a@smile.com.au", "smile.com.au", "other-test.com")))
    assert with_columns.rows == 2

    with pytest.raises(TooManyRows):
        ValueFile(max_rows=2).feed(b"a@a-test.com\nb@b-test.com\nc@c-test.com\n")
    with pytest.raises(NotText):
        ValueFile().feed(b"PK\x03\x04\x00\x00")
    with pytest.raises(NotText):
        ValueFile().feed(b"\xff\xfe\n")


async def test_a_removal_token_carries_the_hash_and_nothing_else() -> None:
    kind, hashed = store.parse("owner@smile.com.au")
    token = store._encode_token(kind, hashed)
    assert store._decode_token(token) == (kind, hashed)
    assert store._encode_token(kind, hashed) != token  # 256 random bits each time
    assert b"smile" not in store._decode_token(token)[1]
    for bad in ("", "abc", token[:-4], "!" * 87):
        assert store._decode_token(bad) is None


async def test_proof_of_control_needs_the_address_itself_or_one_at_the_domain() -> None:
    proof = router_module._proof
    assert proof("email", "owner@smile.com.au", "Owner@Smile.com.au") == "address"
    assert proof("email", "owner@smile.com.au", "other@smile.com.au") is None
    assert proof("domain", "smile.com.au", "owner@smile.com.au") == "domain"
    assert proof("domain", "smile.com.au", "owner@mail.smile.com.au") == "domain"
    assert proof("domain", "smile.com.au", "owner@notsmile.com.au") is None
    assert proof("domain", "smile.com.au", "owner@gmail.com") is None


async def test_import_streams_the_multipart_body_into_hashes(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = wired(tmp_path)
    added: list[tuple] = []

    async def add_entries(session, org_id, entries, *, source, user_id=None):
        entries = list(entries)
        added.append((org_id, source, user_id, entries))
        return len(entries) - 1

    monkeypatch.setattr(store, "add_entries", add_entries)
    admin = app.session_headers(FAKE_ADMIN)
    # Larger than one read of the body, so the file crosses chunk boundaries.
    people = [f"person{n}@customer-test.com" for n in range(4000)]
    content = ("email,name\n" + "".join(f"{email},Someone\n" for email in people) + "broken value,Bad\n").encode()
    files = {"file": ("optouts.csv", content, "text/csv")}
    async with app.client() as client:
        imported = await client.post("/api/v2/suppression/import", headers=admin, files=files, data={"reason": "CRM export"})
        by_member = await client.post("/api/v2/suppression/import", headers=app.session_headers(FAKE_MEMBER), files=files)
        by_key = await client.post("/api/v2/suppression/import", headers=KEY_A, files=files)
        no_file = await client.post("/api/v2/suppression/import", headers=admin, files={"other": ("a.txt", b"x", "text/plain")})
        binary = await client.post("/api/v2/suppression/import", headers=admin, files={"file": ("a.zip", b"PK\x00\x01", "application/zip")})
        as_json = await client.post("/api/v2/suppression/import", headers=admin, json={"file": "x"})
        huge = await client.post(
            "/api/v2/suppression/import", headers=admin, files={"file": ("big.txt", b"a" * (10 * 1024 * 1024 + 1), "text/plain")}
        )
        monkeypatch.setattr(router_module, "ValueFile", lambda: ValueFile(max_rows=2))
        too_long = await client.post("/api/v2/suppression/import", headers=admin, files=files)

    assert imported.status_code == 200, imported.text
    assert imported.json() == {
        "added": 3999,
        "already_present": 1,
        "invalid_count": 1,
        "invalid_sample": [{"line": 4002, "value": "broken value", "error": "Not an email address or domain: 'broken value'"}],
    }
    ((org_id, source, user_id, entries),) = added
    assert (org_id, source, user_id) == ("org_a", "import", "usr_a")
    assert {(entry.kind, entry.value_hash) for entry in entries} == set(map(store.parse, people))
    assert {entry.reason for entry in entries} == {"CRM export"}
    assert error_code(by_member) == (403, "forbidden")
    assert error_code(by_key) == (403, "session_required")
    assert error_code(no_file) == (422, "validation_failed")
    assert error_code(binary) == (422, "validation_failed")
    assert as_json.status_code in (400, 403)
    assert error_code(huge) == (413, "payload_too_large")
    assert error_code(too_long) == (413, "payload_too_large")


async def test_add_and_check_shape_their_answers(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = wired(tmp_path)
    seen: list[tuple] = []

    async def add_entries(session, org_id, entries, *, source, user_id=None):
        seen.append((org_id, source, user_id, sorted((entry.kind, entry.reason) for entry in entries)))
        return 1

    async def check_values(session, org_id, values):
        return [store.Checked(value, "email", True, "global") for value in values]

    monkeypatch.setattr(store, "add_entries", add_entries)
    monkeypatch.setattr(store, "check_values", check_values)
    entries = [
        {"value": "Info@Smile.com.au", "reason": "asked by phone"},
        {"value": "info@smile.com.au"},
        {"value": "https://www.blocked-test.com/contact"},
        {"value": "facebook.com"},
    ]
    async with app.client() as client:
        added = await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": entries})
        none = await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": []})
        too_many = await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": [{"value": "a@b-test.com"}] * 1001})
        read_only = await client.post("/api/v2/suppression", headers=KEY_A_READ, json={"entries": entries})
        checked = await client.post("/api/v2/suppression/check", headers=KEY_A_READ, json={"values": ["a@b-test.com"]})
        bad_filter = await client.get("/api/v2/suppression?value=facebook.com", headers=KEY_A)

    assert added.json()["added"] == 1 and added.json()["already_present"] == 2
    assert [bad["value"] for bad in added.json()["invalid"]] == ["facebook.com"]
    # Two spellings of one address are one entry, with the first reason given.
    assert seen == [("org_a", "manual", None, [("domain", None), ("email", "asked by phone")])]
    assert error_code(none) == (422, "validation_failed")
    assert error_code(too_many) == (422, "validation_failed")
    assert error_code(read_only) == (403, "insufficient_scope")
    assert checked.json() == {"results": [{"value": "a@b-test.com", "kind": "email", "blocked": True, "by": "global"}]}
    assert error_code(bad_filter) == (422, "validation_failed")


async def test_the_public_pair_answers_the_same_whatever_is_sent(tmp_path, monkeypatch, caplog) -> None:
    app = wired(tmp_path, email_mode="log")
    opened: list[tuple] = []

    async def open_removal_request(session, kind, hashed, contact_email, now):
        opened.append((kind, hashed, contact_email))
        return "tok_1", "the-secret"

    async def confirm_removal(session, token, now):
        return ("tok_1", 77) if token == "the-secret" else None

    monkeypatch.setattr(store, "open_removal_request", open_removal_request)
    monkeypatch.setattr(store, "confirm_removal", confirm_removal)
    url = "/api/v2/public/removal-requests"
    async with app.client() as client:
        with caplog.at_level(logging.INFO, logger=router_module.__name__):
            proven = await client.post(url, json={"value": "smile.com.au", "contact_email": "owner@mail.smile.com.au"})
            unproven = await client.post(url, json={"value": "smile.com.au", "contact_email": "rival@other-test.com"})
        nonsense = await client.post(url, json={"value": "???", "contact_email": "owner@smile.com.au"})
        no_contact = await client.post(url, json={"value": "smile.com.au", "contact_email": "smile.com.au"})
        confirmed = await client.post(f"{url}/confirm", json={"token": "the-secret"})
        refused = await client.post(f"{url}/confirm", json={"token": "something-else"})

    for answer in (proven, unproven, nonsense, no_contact):
        assert (answer.status_code, answer.json()) == (202, {})
    assert [(kind, contact) for kind, _, contact in opened] == [
        ("domain", "owner@mail.smile.com.au"), ("domain", "rival@other-test.com"),
    ]  # fmt: skip
    assert opened[0][1] == store.parse("smile.com.au")[1]
    # In `log` mode the link goes to the log, and only when the contact address could prove control.
    assert caplog.text.count("confirm with token the-secret") == 1
    assert confirmed.status_code == 204 and confirmed.content == b""
    assert error_code(refused) == (422, "invalid_token")
    ((queue, task_name, message),) = app.sent.messages
    assert (queue, task_name, message.job, message.args) == ("scheduled", "scheduled.job", "suppression.purge", {"entry_id": 77})
    assert JobMessage.model_validate(message.model_dump()) == JobMessage(job="suppression.purge", args={"entry_id": 77})


# Postgres


async def test_add_list_check_and_delete(stack: Stack) -> None:
    member, admin = stack.session_headers(stack.member), stack.session_headers(stack.admin)
    entries = [
        {"value": "Info@Smile.com.au", "reason": "asked by phone"},
        {"value": "https://www.blocked-test.com/contact"},
        {"value": "info@smile.com.au"},
        {"value": "facebook.com"},
        {"value": "nonsense"},
    ]
    async with stack.client() as client:
        added = await client.post("/api/v2/suppression", headers=member, json={"entries": entries})
        repeat = await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": entries[:2]})
        listed = await client.get("/api/v2/suppression?include_total=true", headers=KEY_A_READ)
        by_value = await client.get("/api/v2/suppression?value=INFO@smile.com.au", headers=KEY_A)
        by_kind = await client.get("/api/v2/suppression?kind=domain&origin=manual", headers=KEY_A)
        none_imported = await client.get("/api/v2/suppression?origin=import", headers=KEY_A)
        values = ["info@smile.com.au", "x@mail.blocked-test.com", "shop.blocked-test.com", "free@other-test.com", "???"]
        checked = await client.post("/api/v2/suppression/check", headers=KEY_A_READ, json={"values": values})
        entry_id = by_value.json()["data"][0]["id"]
        by_member = await client.delete(f"/api/v2/suppression/{entry_id}", headers=member)
        by_key = await client.delete(f"/api/v2/suppression/{entry_id}", headers=KEY_A)
        by_admin = await client.delete(f"/api/v2/suppression/{entry_id}", headers=admin)
        again = await client.delete(f"/api/v2/suppression/{entry_id}", headers=admin)
        after = await client.post("/api/v2/suppression/check", headers=KEY_A, json={"values": ["info@smile.com.au"]})
        empty = await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": []})
        read_only = await client.post("/api/v2/suppression", headers=KEY_A_READ, json={"entries": entries[:1]})

    assert added.status_code == 200
    assert (added.json()["added"], added.json()["already_present"]) == (2, 1)
    assert [bad["value"] for bad in added.json()["invalid"]] == ["facebook.com", "nonsense"]
    assert "shared by many" in added.json()["invalid"][0]["error"]
    assert repeat.json() == {"added": 0, "already_present": 2, "invalid": []}

    page = listed.json()
    assert page["total"] == 2
    assert [entry["id"] for entry in page["data"]] == sorted((entry["id"] for entry in page["data"]), reverse=True)
    email_entry = next(entry for entry in page["data"] if entry["kind"] == "email")
    domain_entry = next(entry for entry in page["data"] if entry["kind"] == "domain")
    assert set(email_entry) == {
        "id", "kind", "value", "value_hash", "reason", "origin", "provider", "source_ref", "created_by", "created_at",
    }  # fmt: skip
    assert email_entry["value"] is None and len(email_entry["value_hash"]) == 64
    assert (email_entry["reason"], email_entry["origin"], email_entry["provider"]) == ("asked by phone", "manual", None)
    assert email_entry["created_by"] == stack.member.user_id
    assert "smile" not in listed.text
    assert [entry["id"] for entry in by_value.json()["data"]] == [email_entry["id"]]
    assert [entry["id"] for entry in by_kind.json()["data"]] == [domain_entry["id"]]
    assert none_imported.json()["data"] == []

    assert checked.json()["results"] == [
        {"value": "info@smile.com.au", "kind": "email", "blocked": True, "by": "org"},
        {"value": "x@mail.blocked-test.com", "kind": "email", "blocked": True, "by": "org"},
        {"value": "shop.blocked-test.com", "kind": "domain", "blocked": True, "by": "org"},
        {"value": "free@other-test.com", "kind": "email", "blocked": False, "by": None},
        {"value": "???", "kind": None, "blocked": False, "by": None},
    ]
    assert error_code(by_member) == (403, "forbidden")
    assert error_code(by_key) == (403, "session_required")
    assert by_admin.status_code == 204
    assert error_code(again) == (404, "not_found")
    assert after.json()["results"][0]["blocked"] is False
    assert error_code(empty) == (422, "validation_failed")
    assert error_code(read_only) == (403, "insufficient_scope")
    audited = await stack.scalar(
        "SELECT array_agg(action ORDER BY id) FROM audit_log WHERE org_id = :org", org=stack.org_a
    )
    assert audited == ["suppression.added", "suppression.removed"]


async def test_entries_page_by_cursor_newest_first(stack: Stack) -> None:
    entries = [{"value": f"person{n}@page-test.com"} for n in range(5)]
    async with stack.client() as client:
        await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": entries})
        first = await client.get("/api/v2/suppression?limit=2", headers=KEY_A)
        second = await client.get(f"/api/v2/suppression?limit=2&cursor={first.json()['next_cursor']}", headers=KEY_A)
        third = await client.get(f"/api/v2/suppression?limit=2&cursor={second.json()['next_cursor']}", headers=KEY_A)
        moved = await client.get(f"/api/v2/suppression?kind=email&cursor={first.json()['next_cursor']}", headers=KEY_A)
    seen = [entry["id"] for page in (first, second, third) for entry in page.json()["data"]]
    assert len(seen) == 5 and seen == sorted(seen, reverse=True)
    assert third.json()["next_cursor"] is None
    assert error_code(moved) == (422, "validation_failed")


async def test_import_reads_a_file_and_only_admins_may(stack: Stack, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, member = stack.session_headers(stack.admin), stack.session_headers(stack.member)
    content = b"email,name\nold@customer-test.com,Old\nbroken value,Bad\nnew@customer-test.com,New\n"
    files = {"file": ("optouts.csv", content, "text/csv")}
    async with stack.client() as client:
        await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": [{"value": "old@customer-test.com"}]})
        imported = await client.post("/api/v2/suppression/import", headers=admin, files=files, data={"reason": "CRM export"})
        by_member = await client.post("/api/v2/suppression/import", headers=member, files=files)
        by_key = await client.post("/api/v2/suppression/import", headers=KEY_A, files=files)
        no_file = await client.post("/api/v2/suppression/import", headers=admin, files={"other": ("a.txt", b"x", "text/plain")})
        binary = await client.post("/api/v2/suppression/import", headers=admin, files={"file": ("a.zip", b"PK\x00\x01", "application/zip")})
        monkeypatch.setattr(router_module, "ValueFile", lambda: ValueFile(max_rows=2))
        too_long = await client.post("/api/v2/suppression/import", headers=admin, files=files)
        listed = await client.get("/api/v2/suppression?origin=import", headers=KEY_A)

    assert imported.status_code == 200
    body = imported.json()
    assert (body["added"], body["already_present"], body["invalid_count"]) == (1, 1, 1)
    assert body["invalid_sample"] == [
        {"line": 3, "value": "broken value", "error": "Not an email address or domain: 'broken value'"}
    ]
    assert error_code(by_member) == (403, "forbidden")
    assert error_code(by_key) == (403, "session_required")
    assert error_code(no_file) == (422, "validation_failed")
    assert error_code(binary) == (422, "validation_failed")
    assert error_code(too_long) == (413, "payload_too_large")
    (entry,) = listed.json()["data"]
    assert (entry["origin"], entry["reason"], entry["created_by"]) == ("import", "CRM export", stack.admin.user_id)


async def test_concurrent_adds_of_one_value_make_one_entry(stack: Stack) -> None:
    spellings = ["race@once-test.com", "RACE@once-test.com", " race@once-test.com "] * 4
    # Overlapping bulk adds in opposite orders must not deadlock either.
    bulk = [{"value": f"p{n}@bulk-test.com"} for n in range(30)]
    async with stack.client() as client:
        single = [client.post("/api/v2/suppression", headers=KEY_A, json={"entries": [{"value": v}]}) for v in spellings]
        many = [client.post("/api/v2/suppression", headers=KEY_A, json={"entries": order}) for order in (bulk, bulk[::-1]) * 2]
        answers = await asyncio.gather(*single, *many)

    assert {answer.status_code for answer in answers} == {200}
    assert sum(answer.json()["added"] for answer in answers[: len(spellings)]) == 1
    assert sum(answer.json()["added"] for answer in answers[len(spellings) :]) == 30
    kind, hashed = store.parse("race@once-test.com")
    stored = await stack.scalar(
        "SELECT count(*) FROM suppression_entries WHERE org_id = :org AND kind = :kind AND value_hash = :hash",
        org=stack.org_a, kind=kind, hash=hashed,
    )  # fmt: skip
    assert stored == 1
    assert await stack.scalar("SELECT count(*) FROM suppression_entries WHERE org_id = :org", org=stack.org_a) == 31


async def test_one_organisations_entries_neither_show_nor_apply_to_another(stack: Stack) -> None:
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        await client.post("/api/v2/suppression", headers=KEY_B, json={"entries": [{"value": "theirs@b-test.com"}]})
        theirs = (await client.get("/api/v2/suppression", headers=KEY_B)).json()["data"][0]["id"]
        mine = await client.get("/api/v2/suppression?include_total=true", headers=KEY_A)
        found = await client.get("/api/v2/suppression?value=theirs@b-test.com", headers=KEY_A)
        checked = await client.post("/api/v2/suppression/check", headers=KEY_A, json={"values": ["theirs@b-test.com"]})
        deleted = await client.delete(f"/api/v2/suppression/{theirs}", headers=admin)
        still = await client.post("/api/v2/suppression/check", headers=KEY_B, json={"values": ["theirs@b-test.com"]})

    assert mine.json() == {"data": [], "next_cursor": None, "total": 0}
    assert found.json()["data"] == []
    assert checked.json()["results"][0]["blocked"] is False
    assert error_code(deleted) == (404, "not_found")
    assert still.json()["results"][0] == {"value": "theirs@b-test.com", "kind": "email", "blocked": True, "by": "org"}


async def test_a_value_suppressed_after_it_was_stored_disappears_from_what_is_read(stack: Stack) -> None:
    leads = [
        lead("r1", "Kept", website="https://kept-test.com", emails=("info@kept-test.com", "jo@kept-test.com")),
        lead("r2", "Gone", website="https://www.gone-test.com", emails=("info@gone-test.com",)),
    ]
    search_id, lead_ids = await stack.seed_search(stack.org_a, leads)
    selection = Selection(search_id=search_id)

    async def readable(org_id: str) -> dict[str, list[str]]:
        async with stack.api() as session, session.begin():
            await set_org(session, org_id)
            stored, _ = await export_store.read_leads(session, org_id, selection, after=None, limit=10)
            visible = await store.visible_leads(session, org_id, stored)
        return {item.name: [email.value for email in item.emails] for item in visible}

    before = await readable(stack.org_a)
    async with stack.client() as client:
        entries = [{"value": "jo@kept-test.com"}, {"value": "gone-test.com"}]
        await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": entries})
    after = await readable(stack.org_a)

    assert before == {"Kept": ["info@kept-test.com", "jo@kept-test.com"], "Gone": ["info@gone-test.com"]}
    # The address is removed from its lead; the lead whose site is suppressed is omitted altogether.
    assert after == {"Kept": ["info@kept-test.com"]}
    # The rows themselves are untouched: suppression hides, the purge of a global removal deletes.
    assert await stack.scalar("SELECT count(*) FROM lead_contacts WHERE search_id = :id AND kind = 'email'", id=search_id) == 3
    assert await readable(stack.org_b) == {}


async def test_a_public_removal_request_joins_the_global_list_once_confirmed(
    pk_migrated_database_url: str, tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    logged = await open_stack(pk_migrated_database_url, tmp_path / "objects", email_mode="log")
    try:
        value = f"owner@removal-{logged.org_a[-8:].lower()}-test.com"
        request = {"value": value, "contact_email": value, "note": "please remove us"}
        async with logged.client() as client:
            with caplog.at_level(logging.INFO, logger=router_module.__name__):
                asked = await client.post("/api/v2/public/removal-requests", json=request)
            invalid = await client.post("/api/v2/public/removal-requests", json={"value": "???", "contact_email": "x@y-test.com"})
            unproven = await client.post(
                "/api/v2/public/removal-requests", json={"value": "rival-test.com", "contact_email": "me@elsewhere-test.com"}
            )
            before = await client.post("/api/v2/suppression/check", headers=KEY_A, json={"values": [value]})
            (token,) = re.findall(r"confirm with token (\S+)", caplog.text)
            bad = await client.post("/api/v2/public/removal-requests/confirm", json={"token": token[:-2] + "zz"})
            # Two clicks on the link at once: one of them confirms.
            clicks = await asyncio.gather(
                *(client.post("/api/v2/public/removal-requests/confirm", json={"token": token}) for _ in range(4))
            )
            for_a = await client.post("/api/v2/suppression/check", headers=KEY_A, json={"values": [value]})
            for_b = await client.post("/api/v2/suppression/check", headers=KEY_B, json={"values": [value]})
            listed = await client.get("/api/v2/suppression", headers=KEY_A)

        assert (asked.status_code, asked.json()) == (202, {})
        assert (invalid.status_code, invalid.json()) == (202, {})
        assert (unproven.status_code, unproven.json()) == (202, {})
        assert caplog.text.count("confirm with token") == 1  # no link without proof of control
        assert before.json()["results"][0]["blocked"] is False
        assert error_code(bad) == (422, "invalid_token")
        assert sorted(click.status_code for click in clicks) == [204, 422, 422, 422]
        assert for_a.json()["results"][0]["by"] == "global"
        assert for_b.json()["results"][0]["by"] == "global"
        assert listed.json()["data"] == []  # the global list is never listed

        kind, hashed = store.parse(value)
        row = await logged.scalar(
            "SELECT source || ' ' || source_ref FROM suppression_entries WHERE org_id IS NULL AND value_hash = :hash",
            hash=hashed,
        )
        assert re.fullmatch(r"removal_request tok_\w+", row)
        (queue, task_name, message), = logged.sent.messages
        assert (queue, task_name, message.job) == ("scheduled", "scheduled.job", "suppression.purge")
        assert isinstance(message.args["entry_id"], int)
        assert await logged.scalar(
            "SELECT count(*) FROM audit_log WHERE action = 'removal_request.confirmed' AND target_id = :id",
            id=str(message.args["entry_id"]),
        ) == 1
    finally:
        await close_stack(logged)
