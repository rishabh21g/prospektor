"""Clay through the push pipeline and the API on a real Postgres.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. Clay's side is `httpx.MockTransport`: no network.
"""

import httpx
import pytest
import pytest_asyncio
from api_v2_fixtures import KEY_A, Stack, error_code, lead, stack  # noqa: F401  (`stack` is a fixture)
from test_integration_clay import PUBLIC, URL, Table
from test_integration_push import NOW, Bench, as_owner, as_worker, leads_of  # noqa: F401  (fixtures)
from test_storage_ports import new_org

from prospektor.integrations import connections, push
from prospektor.integrations.provider import Credentials
from prospektor.integrations.providers.clay import Clay
from prospektor.storage import integrations as store
from prospektor.storage.leads import PgLeads

pytestmark = pytest.mark.asyncio
V2 = "/api/v2"
OTHER_URL = "https://api.clay.com/v3/sources/webhook/another-table-wxyz9876"


def clay_over(table: Table) -> Clay:
    async def resolve(host: str, port: int) -> list[str]:
        return [PUBLIC]

    async def no_wait(seconds: float) -> None:
        return None

    return Clay(transport=httpx.MockTransport(table), resolve=resolve, sleep=no_wait)


class ClayBench(Bench):
    """A bench whose target is the real Clay provider, connected the way the API connects it."""

    async def connect(self, **settings) -> None:
        row = await connections.connect_pasted(
            self.scoped, self.runtime.ring, self.crm, Credentials(webhook_url=URL), label="Dentists table",
            settings=settings, acknowledgement=None, user_id=None,
        )  # fmt: skip
        self.connection_id = row.id

    async def start(self, selection: dict, key: str | None = None, **options) -> str:
        async with self.scoped() as session, session.begin():
            rules = await store.mappings(session, self.org_id, self.connection_id)
            run, _ = await store.create_run(
                session, self.org_id, self.connection_id, trigger="manual", selection=selection, options=options,
                mapping=rules, idempotency_key=key, created_by=None,
            )  # fmt: skip
        return run.id

    async def settings(self) -> dict:
        async with self.scoped() as session:
            return dict((await store.get_connection(session, self.org_id, self.connection_id)).settings)

    async def status(self) -> str:
        async with self.scoped() as session:
            return (await store.get_connection(session, self.org_id, self.connection_id)).status


@pytest_asyncio.fixture
async def bench(as_worker, as_owner, monkeypatch):  # noqa: F811
    sent: list = []

    async def enqueue(queue, name, message, delay=None):
        sent.append((name, message, delay))

    monkeypatch.setattr(push.tasks, "enqueue", enqueue)
    table = Table()
    made = ClayBench(as_worker, await new_org(as_owner), clay_over(table), sent)
    made.table = table
    await made.connect()
    return made


async def test_a_push_posts_one_row_a_lead_counts_each_and_a_second_push_posts_nothing(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 3)

    run_id = await bench.push({"search_id": search_id})
    again = await bench.push({"search_id": search_id})

    run, items = await bench.run(run_id), await bench.items(run_id)
    assert (run.status, run.total_items, run.created_count, run.batches_total) == ("succeeded", 3, 3, 3)
    assert {(item.object_kind, item.status, item.external_id) for item in items} == {("row", "created", None)}
    assert len(bench.table.seen) == 3 and all("prospektor_id" in sent for sent in bench.table.rows())
    assert (await bench.settings())["submissions_used"] == 3
    assert ((await bench.run(again)).skipped_count, len(bench.table.seen)) == (3, 3)


async def test_a_changed_lead_is_not_sent_again_unless_the_run_asks_to_resend(bench, as_owner):  # noqa: F811
    search_id, lead_ids = await leads_of(as_owner, bench.org_id, 1)
    await bench.push({"search_id": search_id})
    async with as_owner() as session, session.begin():
        await PgLeads(session, bench.org_id).set_score(search_id, lead_ids[0], score=77, reasons=["fits"], signals=None)

    kept = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, kept, bench.runtime)
    await bench.drain()
    resent = await bench.start({"search_id": search_id}, resend=True)
    await push.plan(bench.org_id, resent, bench.runtime)
    await bench.drain()

    assert [item.error_code for item in await bench.items(kept)] == ["already_sent"]
    assert (await bench.run(resent)).created_count == 1 and bench.table.rows()[-1]["score"] == 77
    assert (await bench.settings())["submissions_used"] == 2


async def test_a_429_puts_the_row_back_slows_the_run_and_the_row_is_then_sent_once(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    bench.table.answers = [httpx.Response(429, headers={"Retry-After": "7"})]
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)

    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    assert [item.status for item in await bench.items(run_id)] == ["pending"]
    assert (await bench.run(run_id)).options["rate_divisor"] == 2
    assert [(name, delay) for name, _, delay in bench.sent[1:]] == [(push.RUN_BATCH, 7.0)]
    bench.sent.pop(0)
    await bench.drain()
    assert (await bench.run(run_id)).status == "succeeded" and len(bench.table.seen) == 2
    assert (await bench.settings())["submissions_used"] == 1


async def test_a_post_with_no_answer_is_unknown_is_not_counted_and_a_retry_run_sends_it(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    bench.table.answers = [httpx.ReadTimeout("slow")]

    run_id = await bench.push({"search_id": search_id})

    run, (item,) = await bench.run(run_id), await bench.items(run_id)
    assert (run.status, item.status, item.error_code) == ("failed", "unknown", "network")
    assert (await bench.settings())["submissions_used"] == 0
    async with bench.scoped() as session:
        assert len(await store.retry_lead_ids(session, bench.org_id, run_id)) == 1


async def test_a_5xx_is_retried_with_backoff_and_ends_unknown_not_failed(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    bench.table.answers = [httpx.Response(503)] * push.MAX_ATTEMPTS
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)

    await bench.drain()

    (item,) = await bench.items(run_id)
    assert (item.status, item.error_code, item.attempts) == ("unknown", "target_error", push.MAX_ATTEMPTS)
    assert len(bench.table.seen) == push.MAX_ATTEMPTS


async def test_a_deleted_webhook_pauses_the_run_and_a_new_url_sends_the_waiting_rows_with_a_fresh_count(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 2)
    bench.table.answers = [httpx.Response(200), httpx.Response(404)]

    run_id = await bench.push({"search_id": search_id})

    assert ((await bench.run(run_id)).status, await bench.status()) == ("paused", "needs_reauth")
    assert sorted(item.status for item in await bench.items(run_id)) == ["created", "pending"]

    await connections.replace_secret(bench.scoped, bench.runtime.ring, bench.crm, bench.connection_id, Credentials(webhook_url=OTHER_URL))
    async with bench.scoped() as session, session.begin():
        await store.set_run(session, bench.org_id, run_id, only_if=("paused",), status="running", error_code=None)
    await push.run_batch(bench.org_id, run_id, 1, bench.runtime)

    assert (await bench.run(run_id)).status == "succeeded" and await bench.status() == "active"
    assert bench.table.seen[-1].url.path.endswith("another-table-wxyz9876")
    assert (await bench.settings())["submissions_used"] == 1


async def test_at_the_cap_the_run_pauses_before_posting_and_auto_delete_lifts_it(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 1)
    async with bench.scoped() as session, session.begin():
        await store.update_connection(session, bench.org_id, bench.connection_id, label=None, settings={"submissions_used": 50_000})

    run_id = await bench.push({"search_id": search_id})

    run = await bench.run(run_id)
    assert (run.status, run.error_code, bench.table.seen, await bench.status()) == ("paused", "quota_exhausted", [], "active")
    async with bench.scoped() as session, session.begin():
        await store.update_connection(session, bench.org_id, bench.connection_id, label=None, settings={"auto_delete": True})
        await store.set_run(session, bench.org_id, run_id, only_if=("paused",), status="running", error_code=None)
    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)
    assert (await bench.run(run_id)).status == "succeeded" and len(bench.table.seen) == 1


async def test_a_run_limited_to_the_first_n_plans_no_more(bench, as_owner):  # noqa: F811
    search_id, _ = await leads_of(as_owner, bench.org_id, 5)

    run_id = await bench.start({"search_id": search_id}, limit=2)
    await push.plan(bench.org_id, run_id, bench.runtime)
    await bench.drain()

    assert ((await bench.run(run_id)).total_items, len(bench.table.seen)) == (2, 2)


# Through the API


@pytest.fixture
def table(stack: Stack) -> Table:  # noqa: F811
    made = Table()
    stack.app.state.providers = {"clay": clay_over(made)}
    return made


def pasted(url: str = URL, **more) -> dict:
    return {"provider": "clay", "label": "Dentists table", "secret": {"webhook_url": url}} | more


async def test_clay_is_connected_by_its_url_with_or_without_a_test_row(stack: Stack, table: Table):  # noqa: F811
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        offered = (await client.get(f"{V2}/integrations", headers=KEY_A)).json()["data"]
        elsewhere = await client.post(f"{V2}/connections", json=pasted("https://hooks.example.com/x"), headers=admin)
        wrong_policy = await client.post(f"{V2}/connections", json=pasted(settings={"contact_policy": "role_contact"}), headers=admin)
        quiet = await client.post(f"{V2}/connections", json=pasted(), headers=admin)
        posted_before_test = len(table.seen)
        twice = await client.post(f"{V2}/connections", json=pasted(send_test=True), headers=admin)
        table.answers = [httpx.Response(401)]
        bad_token = await client.post(f"{V2}/connections", json=pasted(OTHER_URL, send_test=True), headers=admin)
        tested = await client.post(f"{V2}/connections", json=pasted(OTHER_URL, send_test=True), headers=admin)
        mapped = (await client.get(f"{V2}/connections/{quiet.json()['id']}/mappings", headers=KEY_A)).json()["data"]

    assert [(row["name"], row["label"], row["auth_kinds"]) for row in offered] == [("clay", "Clay", ["webhook_url"])]
    assert [field["name"] for field in offered[0]["secret_fields"]] == ["webhook_url", "auth_header", "auth_token"]
    assert error_code(elsewhere) == (422, "validation_failed") and error_code(wrong_policy) == (422, "validation_failed")
    assert quiet.status_code == 201, quiet.text
    connection = quiet.json()
    assert (connection["auth_kind"], connection["credentials_hint"], posted_before_test) == ("webhook_url", URL[-4:], 0)
    assert connection["settings"] == {"contact_policy": "company_only", "rate_per_second": 5.0, "submissions_used": 0, "submission_cap": 50000}
    assert URL not in quiet.text and len(mapped) == 32
    assert error_code(twice) == (409, "conflict") and error_code(bad_token) == (422, "validation_failed")
    assert tested.status_code == 201 and tested.json()["settings"]["submissions_used"] == 1
    # One refused test row and one accepted: the duplicate was caught before anything was posted.
    assert len(table.seen) == 2
    stored = await stack.scalar("SELECT credentials_enc FROM connections WHERE id = :id", id=connection["id"])
    assert b"clay.com" not in bytes(stored)


async def test_a_push_that_does_not_fit_under_the_cap_is_409_with_the_numbers(stack: Stack, table: Table):  # noqa: F811
    admin = stack.session_headers(stack.admin)
    search_id, _ = await stack.seed_search(stack.org_a, [lead(f"c{n}", f"Biz {n}") for n in range(3)])
    async with stack.client() as client:
        connection_id = (await client.post(f"{V2}/connections", json=pasted(), headers=admin)).json()["id"]
        async with stack.owner() as session, session.begin():
            await store.update_connection(session, stack.org_a, connection_id, label=None, settings={"submissions_used": 49_998})
        path = f"{V2}/connections/{connection_id}/pushes"
        too_many = await client.post(path, json={"selection": {"search_id": search_id}}, headers=admin)
        first_two = await client.post(path, json={"selection": {"search_id": search_id}, "options": {"limit": 2}}, headers=admin)

    assert error_code(too_many) == (409, "conflict")
    assert too_many.json()["error"]["details"] == {"submission_cap": 50_000, "submissions_used": 49_998, "remaining": 2, "requested": 3}
    assert first_two.status_code == 202, first_two.text


async def test_a_new_url_moves_the_connection_and_one_already_connected_is_409(stack: Stack, table: Table):  # noqa: F811
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        first = (await client.post(f"{V2}/connections", json=pasted(send_test=True), headers=admin)).json()
        second = (await client.post(f"{V2}/connections", json=pasted(OTHER_URL), headers=admin)).json()
        taken = await client.patch(f"{V2}/connections/{first['id']}", json={"secret": {"webhook_url": OTHER_URL}}, headers=admin)
        third = "https://api.clay.com/v3/sources/webhook/third-0000"
        moved = await client.patch(f"{V2}/connections/{first['id']}", json={"secret": {"webhook_url": third}}, headers=admin)

    assert error_code(taken) == (409, "conflict") and taken.json()["error"]["details"] == {"connection_id": second["id"]}
    assert moved.status_code == 200, moved.text
    assert (moved.json()["credentials_hint"], moved.json()["settings"]["submissions_used"]) == ("0000", 0)
    assert moved.json()["external_account_id"] != first["external_account_id"]
