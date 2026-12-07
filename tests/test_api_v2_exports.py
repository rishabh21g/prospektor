"""Exports: the endpoints through `create_app()`, the `export.build` task, files and signed links.

The HTTP and task tests need `PROSPEKTOR_TEST_DATABASE_URL`; the file format, the cell neutralising,
the object store, the signed links and the access matrix run anywhere.
"""

import asyncio
import csv
import io
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from api_v2_fixtures import (  # noqa: F401  (`stack` is a fixture)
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
from sqlalchemy import text

from prospektor.core import export_file
from prospektor.core.export_file import ExportContact, ExportLead, ExportSource
from prospektor.interfaces.api_v2.deps import Access
from prospektor.interfaces.api_v2.policy import resolve
from prospektor.interfaces.api_v2.routers import exports as exports_router
from prospektor.interfaces.api_v2.schemas.exports import ExportCreate
from prospektor.storage.objects import (
    SIGNED_URL_SECONDS,
    LinkExpired,
    LinkRefused,
    LinkSigner,
    LocalObjectStore,
    ObjectNotFoundError,
    export_key,
)
from prospektor.tasks import ExportMessage, registry
from prospektor.workers import exports as worker
from prospektor.workers.exports import ExportRuntime

pytestmark = pytest.mark.asyncio

WHEN = datetime(2026, 9, 23, tzinfo=UTC)


def contact(value: str, source: str = "overture", **more) -> ExportContact:
    return ExportContact(value=value, source=source, fetched_at=WHEN, **more)


def export_lead(**changes) -> ExportLead:
    values = {
        "id": "lead_1", "search_id": "srch_1", "place_key": "pk1", "name": "Smile Dental", "category": "dentist",
        "lat": -33.87, "lng": 151.21, "website": "https://smile.com.au", "domain": "smile.com.au",
        "confidence": 0.9, "created_at": WHEN, "core_source": "overture",
        "sources": [ExportSource(source="overture", source_id="08f", fetched_at=WHEN)],
    }  # fmt: skip
    return ExportLead(**(values | changes))


def rows_of(data: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(data.decode("utf-8"))))


async def chunks(*pieces: bytes) -> AsyncIterator[bytes]:
    for piece in pieces:
        yield piece


async def read(store: LocalObjectStore, key: str) -> bytes:
    return b"".join([chunk async for chunk in store.open(key)])


# No services: the file


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
async def test_a_cell_a_spreadsheet_would_run_is_neutralised(start: str) -> None:
    assert export_file.neutralise(f"{start}HYPERLINK(1)") == f"'{start}HYPERLINK(1)"


async def test_numbers_and_ordinary_text_are_left_alone() -> None:
    for cell in ("Smile Dental", "a=b", "", None, -33.87, 12, 0.5):
        assert export_file.neutralise(cell) == cell


async def test_csv_has_v1s_columns_plus_provenance_and_no_live_formula() -> None:
    hostile = export_lead(
        name='=HYPERLINK("http://evil.example","click")',
        address="@SUM(A1)",
        outreach_opener="-2+3",
        phones=[contact("+61299990000"), contact("+61299990000", "site_crawl", page="https://smile.com.au/contact")],
        emails=[
            contact("info@smile.com.au", confirmed=True, kind="generic", mx=True, verification="ok"),
            contact("jo@smile.com.au", "site_crawl", page="https://smile.com.au/team", kind="personal"),
        ],
        sources=[
            ExportSource(source="overture", source_id="08f", fetched_at=WHEN),
            ExportSource(source="google_places", source_id="ChIJ", fetched_at=WHEN, key_owner="customer"),
        ],
        data_tags=["google_places"],
        icp_reasons=["=cmd", "family practice"],
    )
    data = export_file.header("csv", None) + export_file.encode([hostile, export_lead(id="lead_2")], "csv", None)
    first, second = rows_of(data)

    assert list(first) == export_file.COLUMNS
    assert export_file.COLUMNS[-6:] == ["sources", "data_tags", *['mail_provider', 'mail_spf', 'mail_dmarc', 'mail_sender']]
    assert first["name"] == "'=HYPERLINK(\"http://evil.example\",\"click\")"
    assert first["address"] == "'@SUM(A1)"
    assert first["outreach_opener"] == "'-2+3"
    assert first["icp_reasons"] == "'=cmd; family practice"
    # E.164 numbers begin with `+` and get the quote too; a negative coordinate is a number and does not.
    assert first["phones"] == "'+61299990000"
    assert first["lat"] == "-33.87"
    assert not any(cell[:1] in ("=", "+", "@", "\t", "\r") for cell in first.values())
    # One entry per value, with every place it was seen.
    assert first["phone_sources"] == "overture+https://smile.com.au/contact"
    assert first["emails"] == "info@smile.com.au; jo@smile.com.au"
    assert first["email_sources"] == "overture+site; https://smile.com.au/team"
    assert (first["email_types"], first["email_mx"]) == ("generic; personal", "yes; unknown")
    assert first["email_verified"] == "ok; unknown"
    assert first["email_fetched"] == "2026-09-23; 2026-09-23"
    assert (first["sources"], first["data_tags"]) == ("overture; google_places", "google_places")
    assert (second["phones"], second["email_verified"], second["data_tags"]) == ("", "", "")


async def test_chosen_columns_come_in_the_order_asked_and_unknown_ones_are_named() -> None:
    data = export_file.header("csv", ["name", "emails"]) + export_file.encode([export_lead()], "csv", ["name", "emails"])
    assert data.decode() == "name,emails\r\nSmile Dental,\r\n"
    assert export_file.unknown_columns(["name", "site_text", "emails", "password"]) == ["site_text", "password"]


async def test_jsonl_is_one_lead_per_line_without_internal_fields() -> None:
    leads = [export_lead(emails=[contact("a@smile.com.au", via_source="google_places")]), export_lead(id="lead_2")]
    lines = export_file.encode(leads, "jsonl", None).decode().splitlines()
    first = json.loads(lines[0])
    assert export_file.header("jsonl", None) == b""
    assert [json.loads(line)["id"] for line in lines] == ["lead_1", "lead_2"]
    assert first["emails"][0]["key_owner"] == "platform" and first["emails"][0]["fetched_at"].startswith("2026-09-23")
    assert first["sources"] == [{"source": "overture", "source_id": "08f", "fetched_at": "2026-09-23T00:00:00Z"}]
    assert "core_source" not in first and "via_source" not in first["emails"][0]


async def test_excluded_sources_take_their_values_and_their_leads_with_them() -> None:
    mixed = export_lead(
        phones=[contact("+61299990000"), contact("+61288880000", "google_places", key_owner="customer")],
        emails=[contact("a@smile.com.au", "site_crawl", via_source="google_places"), contact("b@smile.com.au", "site_crawl")],
        sources=[ExportSource(source="overture", fetched_at=WHEN), ExportSource(source="google_places", fetched_at=WHEN)],
        data_tags=["google_places"],
    )
    kept = export_file.without_sources(mixed, frozenset({"google_places"}))
    assert kept is not None
    assert [phone.value for phone in kept.phones] == ["+61299990000"]
    assert [email.value for email in kept.emails] == ["b@smile.com.au"]
    assert ([source.source for source in kept.sources], kept.data_tags) == (["overture"], [])
    assert export_file.without_sources(mixed, frozenset()) is mixed
    assert export_file.without_sources(export_lead(core_source="google_places"), frozenset({"google_places"})) is None


async def test_the_create_body_takes_one_selection_and_known_formats() -> None:
    assert ExportCreate.model_validate({"selection": {"search_id": "srch_1"}}).format == "csv"
    assert ExportCreate.model_validate({"selection": {"filter": {}, "exclude_ids": ["x"]}, "format": "jsonl"})
    for wrong in (
        {"selection": {}},
        {"selection": {"search_id": "s", "list_id": "l"}},
        {"selection": {"search_id": "s"}, "format": "xlsx"},
        {"selection": {"search_id": "s"}, "exclude_sources": ["Google Places"]},
        {"selection": {"search_id": "s"}, "columns": []},
        {"selection": {"search_id": "s"}, "extra": 1},
    ):
        with pytest.raises(ValidationError):
            ExportCreate.model_validate(wrong)


# No services: the object store and its links


async def test_local_store_writes_whole_objects_and_replaces_them_at_once(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    key = export_key("org_a", "exp_1", "csv")
    assert key == "exports/org_a/exp_1/leads.csv"
    assert await store.put(key, chunks(b"first,", b"file\n")) == 11
    assert await read(store, key) == b"first,file\n"

    async def broken() -> AsyncIterator[bytes]:
        yield b"half of the "
        raise RuntimeError("the database went away")

    with pytest.raises(RuntimeError):
        await store.put(key, broken())
    # A failed write leaves the earlier object whole and no partial file behind.
    assert await read(store, key) == b"first,file\n"
    assert [path.name for path in (tmp_path / "exports/org_a/exp_1").iterdir()] == ["leads.csv"]

    assert await store.put(key, chunks(b"second\n")) == 7
    assert await read(store, key) == b"second\n"
    await store.delete_prefix("exports/org_a/exp_1")
    assert not await store.exists(key)
    with pytest.raises(ObjectNotFoundError):
        await read(store, key)
    await store.delete(key)  # deleting what is not there is not an error
    await store.delete_prefix("exports/org_a/exp_1")


async def test_two_writers_of_one_object_leave_one_whole_file(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    key = export_key("org_a", "exp_1", "csv")

    async def slow(body: bytes) -> AsyncIterator[bytes]:
        for byte in body:
            await asyncio.sleep(0)
            yield bytes([byte])

    await asyncio.gather(store.put(key, slow(b"a" * 200)), store.put(key, slow(b"b" * 200)))
    assert await read(store, key) in (b"a" * 200, b"b" * 200)
    assert len(list((tmp_path / "exports/org_a/exp_1").iterdir())) == 1


@pytest.mark.parametrize("key", ["../secrets", "/etc/passwd", "exports/../../x", "exports//x", "", "exports/a b"])
async def test_keys_that_could_leave_the_store_are_refused(tmp_path, key: str) -> None:
    store = LocalObjectStore(tmp_path, LinkSigner(b"k" * 32))
    with pytest.raises(ValueError):
        await store.exists(key)
    with pytest.raises(ValueError):
        store.signed_url(key, filename="x.csv")


async def test_a_signed_link_opens_one_object_until_it_expires(tmp_path) -> None:
    now = [1_000_000.0]
    store = LocalObjectStore(tmp_path, LinkSigner(b"k" * 32, lambda: now[0]))
    mine, theirs = export_key("org_a", "exp_1", "csv"), export_key("org_b", "exp_2", "csv")
    link = urlsplit(store.signed_url(mine, filename="leads.csv"))
    query = {name: values[0] for name, values in parse_qs(link.query).items()}
    expires, signature = int(query["expires"]), query["signature"]

    assert link.path == f"/api/v2/objects/{mine}"
    assert expires == 1_000_000 + SIGNED_URL_SECONDS == 1_000_300
    store.verify(mine, "leads.csv", expires, signature)
    # The signature names the object, the file name and the expiry: none can be swapped.
    for key, filename, until in ((theirs, "leads.csv", expires), (mine, "other.csv", expires), (mine, "leads.csv", expires + 600)):
        with pytest.raises(LinkRefused):
            store.verify(key, filename, until, signature)
    with pytest.raises(LinkRefused):
        store.verify(mine, "leads.csv", expires, signature[:-2] + "AA")
    with pytest.raises(LinkRefused):
        LocalObjectStore(tmp_path, LinkSigner(b"z" * 32)).verify(mine, "leads.csv", expires, signature)
    now[0] += SIGNED_URL_SECONDS
    with pytest.raises(LinkExpired):
        store.verify(mine, "leads.csv", expires, signature)


async def test_a_store_without_a_signer_has_no_public_endpoint(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    assert store.signed_url("exports/org_a/exp_1/leads.csv", filename="leads.csv") is None
    with pytest.raises(LinkRefused):
        store.verify("exports/org_a/exp_1/leads.csv", "leads.csv", 2_000_000_000, "anything")


# No services: the routes


async def test_export_routes_declare_the_access_the_reference_gives_them() -> None:
    declared = route_access(bare_app(), "/exports")
    assert declared == reference_access("Exports")
    assert len(declared) == 5
    assert declared["GET", "/exports/{}/download"] == Access(role="member", scope="read")


async def test_create_is_in_the_export_class_and_the_task_is_on_sync() -> None:
    app = bare_app()
    created = resolve({"app": app, "method": "POST", "path": "/api/v2/exports"})
    assert (created.rate_class, created.policy.idempotent) == ("export", True)
    registered = registry.registered("export.build")
    assert (registered.queue, registered.message_type, registered.handler) == ("sync", ExportMessage, worker.build_export)
    # The signed-link route is the local store's stand-in for a bucket endpoint, not part of the API.
    assert not any("/objects" in path for path in app.openapi()["paths"])


def export_row(export_id: str, org_id: str = "org_a", **changes) -> SimpleNamespace:
    values = {
        "id": export_id, "org_id": org_id, "status": "queued", "format": "csv", "selection": {"search_id": "srch_1"},
        "columns": None, "exclude_sources": [], "row_count": None, "size_bytes": None, "object_key": None,
        "error": None, "actor_type": "api_key", "actor_id": "key_a", "created_at": WHEN, "finished_at": None,
        "expires_at": None,
    }  # fmt: skip
    return SimpleNamespace(**(values | changes))


class FakeExports:
    """Stands in for `storage.exports` behind the router: rows by `(org_id, id)`, as the real one filters."""

    def __init__(self, app, monkeypatch: pytest.MonkeyPatch):
        self.rows: dict[tuple[str, str], SimpleNamespace] = {}
        self.statuses = {"srch_1": "done", "srch_running": "running"}
        self.sessions = app.sessions
        for name in ("create", "get", "delete", "search_status"):
            monkeypatch.setattr(exports_router.store, name, getattr(self, name))

    async def create(self, session, org_id, *, selection, file_format, columns, exclude_sources, actor_type, actor_id):
        row = export_row(
            f"exp_{len(self.rows) + 1}", org_id, selection=selection.stored(), format=file_format, columns=columns,
            actor_type=actor_type, actor_id=actor_id,
        )  # fmt: skip
        self.rows[org_id, row.id] = row
        return row

    async def get(self, session, org_id, export_id):
        return self.rows.get((org_id, export_id))

    async def delete(self, session, org_id, export_id):
        return self.rows.pop((org_id, export_id), None) is not None

    async def search_status(self, session, org_id, search_id):
        return self.statuses.get(search_id) if org_id == "org_a" else None

    async def built(self, objects: LocalObjectStore, org_id: str, export_id: str, body: bytes) -> str:
        key = export_key(org_id, export_id, "csv")
        await objects.put(key, chunks(body))
        row = self.rows[org_id, export_id]
        row.status, row.object_key, row.expires_at = "done", key, datetime.now(UTC) + timedelta(days=7)
        return key


async def test_create_answers_202_and_sends_the_task_only_after_the_commit(tmp_path, monkeypatch) -> None:
    app = wired(tmp_path)
    fake = FakeExports(app, monkeypatch)

    async def committed(message):
        return list(app.sessions.log)

    app.sent.look = committed
    async with app.client() as client:
        created = await client.post("/api/v2/exports", headers=KEY_A, json={"selection": {"search_id": "srch_1"}})
        running = await client.post("/api/v2/exports", headers=KEY_A, json={"selection": {"search_id": "srch_running"}})
        not_theirs = await client.post("/api/v2/exports", headers=KEY_B, json={"selection": {"search_id": "srch_1"}})
        bad_column = await client.post(
            "/api/v2/exports", headers=KEY_A, json={"selection": {"search_id": "srch_1"}, "columns": ["site_text"]}
        )
        read_only = await client.post("/api/v2/exports", headers=KEY_A_READ, json={"selection": {"search_id": "srch_1"}})
        early = await client.get("/api/v2/exports/exp_1/download", headers=KEY_A)

    assert created.status_code == 202
    assert created.headers["location"] == "/api/v2/exports/exp_1"
    assert created.json()["status"] == "queued" and created.json()["created_by"] == {"type": "api_key", "id": "key_a"}
    assert app.sent.messages == [("sync", "export.build", ExportMessage(org_id="org_a", export_id="exp_1"))]
    # What the transaction log held when the message left: the request's commit was already in it.
    assert app.sent.seen[0][-1] == "commit"
    assert error_code(running) == (409, "search_not_ready")
    assert error_code(not_theirs) == (404, "not_found")
    assert error_code(bad_column) == (422, "validation_failed")
    assert error_code(read_only) == (403, "insufficient_scope")
    assert error_code(early) == (409, "export_not_ready")
    assert list(fake.rows) == [("org_a", "exp_1")]  # nothing refused left a row or a message


async def test_download_redirects_to_a_link_that_expires_and_opens_nothing_else(tmp_path, monkeypatch) -> None:
    app = wired(tmp_path)
    fake = FakeExports(app, monkeypatch)
    fake.rows["org_a", "exp_a"] = export_row("exp_a")
    fake.rows["org_b", "exp_b"] = export_row("exp_b", "org_b")
    await fake.built(app.objects, "org_a", "exp_a", b"name\r\nOrg A's lead\r\n")
    await fake.built(app.objects, "org_b", "exp_b", b"name\r\nOrg B's lead\r\n")
    async with app.client() as client:
        redirect = await client.get("/api/v2/exports/exp_b/download", headers=KEY_B)
        link = redirect.headers["location"]
        good = await client.get(link)
        # Org B holds a valid link to its own export and points it at org A's.
        moved = await client.get(link.replace("org_b/exp_b", "org_a/exp_a"))
        expires = parse_qs(urlsplit(link).query)["expires"][0]
        extended = await client.get(link.replace(f"expires={expires}", f"expires={int(expires) + 3600}"))
        renamed = await client.get(link.replace("prospektor-exp_b.csv", "evil.html"))
        unsigned = await client.get(urlsplit(link).path)
        traversal = await client.get(link.replace("exports/org_b/exp_b/leads.csv", "exports/../../etc/passwd"))
        direct = [
            await client.get("/api/v2/exports/exp_a", headers=KEY_B),
            await client.get("/api/v2/exports/exp_a/download", headers=KEY_B),
            await client.delete("/api/v2/exports/exp_a", headers=KEY_B),
        ]
        app.clock.offset = 301
        late = await client.get(link)
        app.clock.offset = 0
        fake.rows["org_b", "exp_b"].expires_at = datetime.now(UTC) - timedelta(seconds=1)
        expired = await client.get("/api/v2/exports/exp_b/download", headers=KEY_B)
        deleted = await client.delete("/api/v2/exports/exp_b", headers=KEY_B)

    assert redirect.status_code == 302 and redirect.headers["cache-control"] == "no-store"
    assert link.startswith("/api/v2/objects/exports/org_b/exp_b/leads.csv?")
    assert (good.status_code, good.content) == (200, b"name\r\nOrg B's lead\r\n")
    assert good.headers["content-type"].startswith("text/csv")
    assert good.headers["content-disposition"] == 'attachment; filename="prospektor-exp_b.csv"'
    assert error_code(moved) == (403, "forbidden")
    assert error_code(extended) == (403, "forbidden")
    assert error_code(renamed) == (403, "forbidden")
    assert error_code(unsigned) == (422, "validation_failed")
    assert traversal.status_code in (403, 404)
    assert [error_code(answer) for answer in direct] == [(404, "not_found")] * 3
    assert error_code(late) == (410, "gone")
    assert error_code(expired) == (410, "gone")
    assert deleted.status_code == 204
    assert not await app.objects.exists("exports/org_b/exp_b/leads.csv")
    assert await app.objects.exists("exports/org_a/exp_a/leads.csv")


async def test_a_store_with_no_public_endpoint_streams_the_file_to_the_caller(tmp_path, monkeypatch) -> None:
    app = wired(tmp_path)
    fake = FakeExports(app, monkeypatch)
    fake.rows["org_a", "exp_a"] = export_row("exp_a")
    await fake.built(app.objects, "org_a", "exp_a", b"name\r\nOrg A's lead\r\n")
    app.app.state.object_store = LocalObjectStore(tmp_path)  # no signer, as an internal-only bucket
    async with app.client() as client:
        streamed = await client.get("/api/v2/exports/exp_a/download", headers=KEY_A_READ)
        anonymous = await client.get("/api/v2/exports/exp_a/download")
        no_links = await client.get("/api/v2/objects/exports/org_a/exp_a/leads.csv?expires=9999999999&filename=x&signature=y")
    assert (streamed.status_code, streamed.content) == (200, b"name\r\nOrg A's lead\r\n")
    assert streamed.headers["content-disposition"] == 'attachment; filename="prospektor-exp_a.csv"'
    assert error_code(anonymous) == (401, "unauthenticated")
    assert error_code(no_links) == (403, "forbidden")


# Postgres


def runtime_of(stack: Stack, **more) -> ExportRuntime:
    return ExportRuntime(sessions=stack.worker, objects=LocalObjectStore(stack.objects._root), **more)


LEADS = [
    lead("r1", "=cmd|' /C calc'!A0", website="https://kept-test.com", emails=("info@kept-test.com", "jo@kept-test.com")),
    lead("r2", "Gone Dental", website="https://www.gone-test.com", emails=("info@gone-test.com",)),
    lead("r3", "Plain Dental"),
]


async def create(client, selection: dict, headers=KEY_A, **body) -> dict:
    response = await client.post("/api/v2/exports", headers=headers, json={"selection": selection, **body})
    assert response.status_code == 202, response.text
    return response.json()


async def download(client, export_id: str, headers=KEY_A) -> bytes:
    redirect = await client.get(f"/api/v2/exports/{export_id}/download", headers=headers)
    assert redirect.status_code == 302, redirect.text
    served = await client.get(redirect.headers["location"])
    assert served.status_code == 200, served.text
    return served.content


async def test_an_export_is_accepted_built_by_the_worker_and_downloaded(stack: Stack) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)

    async def committed(message: ExportMessage) -> str | None:
        return await stack.scalar("SELECT status FROM exports WHERE id = :id", id=message.export_id)

    stack.sent.look = committed
    async with stack.client() as client:
        response = await client.post("/api/v2/exports", headers=KEY_A, json={"selection": {"search_id": search_id}})
        created = response.json()
        export_id = created["id"]
        early = await client.get(f"/api/v2/exports/{export_id}/download", headers=KEY_A)

        (queue, task_name, message), = stack.sent.messages
        built = await worker.build(message.org_id, message.export_id, runtime_of(stack))
        done = await client.get(f"/api/v2/exports/{export_id}", headers=KEY_A_READ)
        redirect = await client.get(f"/api/v2/exports/{export_id}/download", headers=KEY_A_READ)
        served = await client.get(redirect.headers["location"])
        listed = await client.get(f"/api/v2/exports?search_id={search_id}", headers=KEY_A)
        other_search = await client.get("/api/v2/exports?search_id=srch_other", headers=KEY_A)

    assert response.status_code == 202
    assert response.headers["location"] == f"/api/v2/exports/{export_id}"
    assert set(created) == {
        "id", "status", "format", "selection", "columns", "row_count", "size_bytes", "created_by", "created_at",
        "finished_at", "expires_at", "error",
    }  # fmt: skip
    assert (created["status"], created["format"], created["selection"]) == ("queued", "csv", {"search_id": search_id})
    assert created["created_by"] == {"type": "api_key", "id": "key_a"}
    assert export_id.startswith("exp_")
    # The message left only after the row was committed: a worker reading at once finds it.
    assert (queue, task_name, message) == ("sync", "export.build", ExportMessage(org_id=stack.org_a, export_id=export_id))
    assert stack.sent.seen == ["queued"]
    assert error_code(early) == (409, "export_not_ready")

    assert built is True
    body = done.json()
    assert (body["status"], body["row_count"], body["error"]) == ("done", 3, None)
    finished, expires = datetime.fromisoformat(body["finished_at"]), datetime.fromisoformat(body["expires_at"])
    assert expires - finished == timedelta(days=7)
    assert redirect.status_code == 302 and redirect.headers["cache-control"] == "no-store"
    assert served.headers["content-type"].startswith("text/csv")
    assert served.headers["content-disposition"] == f'attachment; filename="prospektor-{export_id}.csv"'
    assert len(served.content) == body["size_bytes"]
    rows = rows_of(served.content)
    assert [row["name"] for row in rows] == ["'=cmd|' /C calc'!A0", "Gone Dental", "Plain Dental"]
    assert rows[0]["emails"] == "info@kept-test.com; jo@kept-test.com"
    assert (rows[0]["phones"], rows[0]["phone_sources"], rows[0]["sources"]) == ("'+61299990000", "overture", "overture")
    assert rows[0]["id"].startswith("lead_")
    assert [item["id"] for item in listed.json()["data"]] == [export_id]
    assert other_search.json()["data"] == []
    stored_key = await stack.scalar("SELECT object_key FROM exports WHERE id = :id", id=export_id)
    assert stored_key == f"exports/{stack.org_a}/{export_id}/leads.csv"
    audited = await stack.scalar(
        "SELECT array_agg(action ORDER BY id) FROM audit_log WHERE org_id = :org AND target_id = :id",
        org=stack.org_a, id=export_id,
    )  # fmt: skip
    assert audited == ["export.created", "export.downloaded"]


async def test_a_value_suppressed_after_it_was_stored_is_not_in_a_new_export(stack: Stack) -> None:
    search_id, lead_ids = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "Keep"})).json()["id"]
        await client.post(f"/api/v2/lists/{list_id}/leads", headers=KEY_A, json={"selection": {"ids": lead_ids}})
        before = await create(client, {"search_id": search_id}, format="jsonl")
        await worker.build(stack.org_a, before["id"], runtime_of(stack))

        entries = [{"value": "jo@kept-test.com"}, {"value": "gone-test.com"}]
        await client.post("/api/v2/suppression", headers=KEY_A, json={"entries": entries})
        after = await create(client, {"search_id": search_id}, format="jsonl")
        from_list = await create(client, {"list_id": list_id})
        for export in (after, from_list):
            assert await worker.build(stack.org_a, export["id"], runtime_of(stack))
        old_file = [json.loads(line) for line in (await download(client, before["id"])).splitlines()]
        new_file = [json.loads(line) for line in (await download(client, after["id"])).splitlines()]
        list_file = rows_of(await download(client, from_list["id"]))
        counted = (await client.get(f"/api/v2/exports/{after['id']}", headers=KEY_A)).json()["row_count"]

    assert {item["name"]: [email["value"] for email in item["emails"]] for item in old_file} == {
        LEADS[0].name: ["info@kept-test.com", "jo@kept-test.com"], "Gone Dental": ["info@gone-test.com"], "Plain Dental": [],
    }  # fmt: skip
    # The address is gone from its lead, the lead on the suppressed domain is not in the file at all.
    assert {item["name"]: [email["value"] for email in item["emails"]] for item in new_file} == {
        LEADS[0].name: ["info@kept-test.com"], "Plain Dental": [],
    }  # fmt: skip
    assert counted == 2
    assert sorted(row["emails"] for row in list_file) == ["", "info@kept-test.com"]
    assert b"jo@kept-test.com" not in await read(stack.objects, export_key(stack.org_a, after["id"], "jsonl"))


async def test_two_deliveries_of_export_build_write_one_file(stack: Stack) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, [lead(f"r{n}", f"Lead {n}") for n in range(40)])
    async with stack.client() as client:
        export = await create(client, {"search_id": search_id})
    writes: list[str] = []

    class Counting(LocalObjectStore):
        async def put(self, key, chunks):
            writes.append(key)
            return await super().put(key, chunks)

    # Small batches keep the first build inside its transaction while the others arrive.
    runtimes = [ExportRuntime(sessions=stack.worker, objects=Counting(stack.objects._root), batch_rows=3) for _ in range(4)]
    outcomes = await asyncio.gather(*(worker.build(stack.org_a, export["id"], runtime) for runtime in runtimes))
    redelivered = await worker.build(stack.org_a, export["id"], runtimes[0])

    assert sorted(outcomes) == [False, False, False, True]
    assert redelivered is False
    assert writes == [export_key(stack.org_a, export["id"], "csv")]
    assert len(rows_of(await read(stack.objects, writes[0]))) == 40
    row = await stack.scalar("SELECT status || ' ' || row_count FROM exports WHERE id = :id", id=export["id"])
    assert row == "done 40"


async def test_a_build_whose_export_was_deleted_leaves_no_file(stack: Stack) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        export = await create(client, {"search_id": search_id})
        gate, reached = asyncio.Event(), asyncio.Event()

        class Paused(LocalObjectStore):
            async def put(self, key, chunks):
                size = await super().put(key, chunks)
                reached.set()
                await gate.wait()
                return size

        runtime = ExportRuntime(sessions=stack.worker, objects=Paused(stack.objects._root))
        building = asyncio.create_task(worker.build(stack.org_a, export["id"], runtime))
        await reached.wait()
        deleted = await client.delete(f"/api/v2/exports/{export['id']}", headers=KEY_A)
        gate.set()
        built = await building
        gone = await client.get(f"/api/v2/exports/{export['id']}", headers=KEY_A)

    assert deleted.status_code == 204
    assert built is False
    assert error_code(gone) == (404, "not_found")
    assert not await stack.objects.exists(export_key(stack.org_a, export["id"], "csv"))


async def test_another_organisation_cannot_create_read_download_or_delete(stack: Stack) -> None:
    search_id, lead_ids = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        list_id = (await client.post("/api/v2/lists", headers=KEY_A, json={"name": "Mine"})).json()["id"]
        export = await create(client, {"search_id": search_id})
        await worker.build(stack.org_a, export["id"], runtime_of(stack))
        url = f"/api/v2/exports/{export['id']}"
        refused = [
            await client.post("/api/v2/exports", headers=KEY_B, json={"selection": {"search_id": search_id}}),
            await client.post("/api/v2/exports", headers=KEY_B, json={"selection": {"list_id": list_id}}),
            await client.get(url, headers=KEY_B),
            await client.get(f"{url}/download", headers=KEY_B),
            await client.delete(url, headers=KEY_B),
        ]
        listed = await client.get("/api/v2/exports", headers=KEY_B)
        # Org A's lead ids select nothing for org B: its own export of them is an empty file.
        theirs = await create(client, {"ids": lead_ids}, headers=KEY_B)
        assert await worker.build(stack.org_b, theirs["id"], runtime_of(stack))
        empty = rows_of(await download(client, theirs["id"], KEY_B))
        # A message naming the wrong org for an export builds nothing.
        other = await create(client, {"search_id": search_id})
        crossed = await worker.build(stack.org_b, other["id"], runtime_of(stack))
        intact = await client.get(url, headers=KEY_A)

    assert [error_code(answer) for answer in refused] == [(404, "not_found")] * 5
    assert listed.json()["data"] == []
    assert empty == []
    assert crossed is False
    assert intact.json()["status"] == "done"
    assert await stack.objects.exists(export_key(stack.org_a, export["id"], "csv"))


async def test_a_signed_link_expires_and_cannot_be_moved_to_another_export(stack: Stack) -> None:
    search_a, _ = await stack.seed_search(stack.org_a, LEADS)
    search_b, _ = await stack.seed_search(stack.org_b, [lead("b1", "Org B's lead")])
    async with stack.client() as client:
        mine = await create(client, {"search_id": search_b}, headers=KEY_B)
        theirs = await create(client, {"search_id": search_a})
        await worker.build(stack.org_b, mine["id"], runtime_of(stack))
        await worker.build(stack.org_a, theirs["id"], runtime_of(stack))
        link = (await client.get(f"/api/v2/exports/{mine['id']}/download", headers=KEY_B)).headers["location"]
        good = await client.get(link)
        # Org B holds a valid link to its own export and points it at org A's.
        moved = await client.get(link.replace(f"{stack.org_b}/{mine['id']}", f"{stack.org_a}/{theirs['id']}"))
        split = urlsplit(link)
        expires = parse_qs(split.query)["expires"][0]
        extended = await client.get(link.replace(f"expires={expires}", f"expires={int(expires) + 3600}"))
        unsigned = await client.get(split.path)
        stack.clock.offset = 301
        late = await client.get(link)
        stack.clock.offset = 0
        again = await client.get(f"/api/v2/exports/{mine['id']}/download", headers=KEY_B)

    assert good.status_code == 200 and b"Org B's lead" in good.content
    assert error_code(moved) == (403, "forbidden")
    assert error_code(extended) == (403, "forbidden")
    assert error_code(unsigned) == (422, "validation_failed")
    assert error_code(late) == (410, "gone")
    assert again.status_code == 302  # a fresh link is there for the asking


async def test_what_cannot_be_exported_is_refused_with_the_references_codes(stack: Stack) -> None:
    running, _ = await stack.seed_search(stack.org_a, LEADS, status="running")
    partial, _ = await stack.seed_search(stack.org_a, LEADS, status="partial")
    async with stack.client() as client:
        refused = {
            name: await client.post("/api/v2/exports", headers=KEY_A, json=body)
            for name, body in {
                "running": {"selection": {"search_id": running}},
                "unknown_search": {"selection": {"search_id": "srch_nope"}},
                "unknown_list": {"selection": {"list_id": "list_nope"}},
                "two_ways": {"selection": {"search_id": partial, "ids": ["x"]}},
                "bad_column": {"selection": {"search_id": partial}, "columns": ["name", "site_text"]},
                "columns_for_jsonl": {"selection": {"search_id": partial}, "columns": ["name"], "format": "jsonl"},
            }.items()
        }
        read_only = await client.post("/api/v2/exports", headers=KEY_A_READ, json={"selection": {"search_id": partial}})
        accepted = await create(client, {"search_id": partial}, columns=["name", "emails"], exclude_sources=["overture"])
        assert await worker.build(stack.org_a, accepted["id"], runtime_of(stack))
        chosen = await download(client, accepted["id"])
        missing = await client.get("/api/v2/exports/exp_nope/download", headers=KEY_A)

    assert error_code(refused["running"]) == (409, "search_not_ready")
    assert refused["running"].json()["error"]["details"] == {"status": "running"}
    assert error_code(refused["unknown_search"]) == (404, "not_found")
    assert error_code(refused["unknown_list"]) == (404, "not_found")
    assert error_code(refused["two_ways"]) == (422, "validation_failed")
    assert error_code(refused["bad_column"]) == (422, "validation_failed")
    assert "site_text" in refused["bad_column"].json()["error"]["fields"]["columns"]
    assert error_code(refused["columns_for_jsonl"]) == (422, "validation_failed")
    assert error_code(read_only) == (403, "insufficient_scope")
    # Every lead's core fields came from the excluded source, so the file has its header and no row.
    assert chosen.decode() == "name,emails\r\n"
    assert error_code(missing) == (404, "not_found")
    assert await stack.scalar("SELECT count(*) FROM exports WHERE org_id = :org", org=stack.org_a) == 1


async def test_an_unverified_user_cannot_export_when_verification_is_required(
    pk_migrated_database_url: str, tmp_path
) -> None:
    # With `email_mode="off"` no link can be sent and verification is never asked.
    strict = await open_stack(
        pk_migrated_database_url, tmp_path / "objects", email_mode="log", require_email_verification=True
    )
    try:
        search_id, _ = await strict.seed_search(strict.org_a, LEADS)
        member = strict.session_headers(strict.member)
        body = {"selection": {"search_id": search_id}}
        async with strict.client() as client:
            unverified = await client.post("/api/v2/exports", headers=member, json=body)
            async with strict.owner() as session, session.begin():
                await session.execute(
                    text("UPDATE users SET email_verified_at = now() WHERE id = :id"), {"id": strict.member.user_id}
                )
            verified = await client.post("/api/v2/exports", headers=member, json=body)
        assert error_code(unverified) == (403, "email_not_verified")
        assert verified.status_code == 202
        assert verified.json()["created_by"] == {"type": "user", "id": strict.member.user_id}
    finally:
        await close_stack(strict)


async def test_the_same_idempotency_key_creates_one_export(stack: Stack) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)
    headers = KEY_A | {"Idempotency-Key": "export-once"}
    body = {"selection": {"search_id": search_id}}
    async with stack.client() as client:
        first = await client.post("/api/v2/exports", headers=headers, json=body)
        replay = await client.post("/api/v2/exports", headers=headers, json=body)
    assert (first.status_code, replay.status_code) == (202, 202)
    assert replay.json()["id"] == first.json()["id"]
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert len(stack.sent.messages) == 1


async def test_delete_removes_the_file_and_an_expired_export_is_gone(stack: Stack) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        kept, dropped = await create(client, {"search_id": search_id}), await create(client, {"search_id": search_id})
        for export in (kept, dropped):
            await worker.build(stack.org_a, export["id"], runtime_of(stack))
        read_only = await client.delete(f"/api/v2/exports/{dropped['id']}", headers=KEY_A_READ)
        deleted = await client.delete(f"/api/v2/exports/{dropped['id']}", headers=KEY_A)
        again = await client.delete(f"/api/v2/exports/{dropped['id']}", headers=KEY_A)

        # Eight days on, before the scheduler has run: the file is already refused.
        async with stack.owner() as session, session.begin():
            await session.execute(
                text("UPDATE exports SET expires_at = now() - interval '1 day' WHERE id = :id"), {"id": kept["id"]}
            )
        stale = await client.get(f"/api/v2/exports/{kept['id']}/download", headers=KEY_A)
        counts = await worker.expire_files(stack.owner, stack.objects, datetime.now(UTC))
        expired = await client.get(f"/api/v2/exports/{kept['id']}", headers=KEY_A)
        late = await client.get(f"/api/v2/exports/{kept['id']}/download", headers=KEY_A)
        rebuilt = await worker.build(stack.org_a, kept["id"], runtime_of(stack))

    assert error_code(read_only) == (403, "insufficient_scope")
    assert deleted.status_code == 204
    assert error_code(again) == (404, "not_found")
    assert not await stack.objects.exists(export_key(stack.org_a, dropped["id"], "csv"))
    assert error_code(stale) == (410, "gone")
    assert counts == {"expired": 1}
    assert expired.json()["status"] == "expired"
    assert error_code(late) == (410, "gone")
    assert rebuilt is False
    assert not await stack.objects.exists(export_key(stack.org_a, kept["id"], "csv"))


async def test_the_scheduler_resends_stalled_builds_and_fails_the_abandoned(stack: Stack, monkeypatch) -> None:
    search_id, _ = await stack.seed_search(stack.org_a, LEADS)
    async with stack.client() as client:
        fresh, stalled, abandoned = [await create(client, {"search_id": search_id}) for _ in range(3)]
    async with stack.owner() as session, session.begin():
        for export, age in ((stalled, "15 minutes"), (abandoned, "2 hours")):
            await session.execute(
                text(f"UPDATE exports SET created_at = now() - interval '{age}', status = 'running' WHERE id = :id"),
                {"id": export["id"]},
            )
    resent: list[ExportMessage] = []

    async def enqueue_many(queue, task_name, messages):
        assert (queue, task_name) == ("sync", "export.build")
        resent.extend(messages)

    monkeypatch.setattr(worker.tasks, "enqueue_many", enqueue_many)
    await worker.resend_stalled(stack.owner, datetime.now(UTC))

    # The shared database holds other tests' exports too; these three are judged by their own rows.
    mine = [message for message in resent if message.org_id == stack.org_a]
    assert mine == [ExportMessage(org_id=stack.org_a, export_id=stalled["id"])]
    statuses = {
        name: await stack.scalar("SELECT status FROM exports WHERE id = :id", id=export["id"])
        for name, export in (("fresh", fresh), ("stalled", stalled), ("abandoned", abandoned))
    }
    assert statuses == {"fresh": "queued", "stalled": "running", "abandoned": "failed"}
    # The re-sent message builds the export that was left `running` by a worker that died.
    assert await worker.build(stack.org_a, stalled["id"], runtime_of(stack)) is True
