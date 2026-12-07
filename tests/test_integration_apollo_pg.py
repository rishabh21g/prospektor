"""Apollo through the push pipeline on a real Postgres.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. Apollo's side is `httpx.MockTransport`: no network.
"""

import json

import httpx
import pytest
import pytest_asyncio
from api_v2_fixtures import KEY_A, Stack, error_code, stack  # noqa: F401  (`stack` is a fixture)
from sqlalchemy import select
from test_integration_push import Bench, as_owner, as_worker  # noqa: F401  (fixtures)
from test_storage_ports import new_org, new_search, site_lead, token

from prospektor.core.models import Contact
from prospektor.integrations import push, ratelimit
from prospektor.integrations.provider import RateLimit
from prospektor.integrations.providers.apollo import KEY_ACKNOWLEDGEMENT_VERSION, Apollo
from prospektor.storage import integrations as store
from prospektor.storage.leads import PgLeads

pytestmark = pytest.mark.asyncio


class Crm:
    """Apollo's side: accounts by id, matched on domain when asked to; contacts matched on email."""

    def __init__(self) -> None:
        self.accounts: dict[str, dict] = {}
        self.contacts: dict[str, dict] = {}
        self.requests: list[tuple[str, dict]] = []
        self.die_at: int | None = None  # the request, counted from one, after which the worker dies

    def _create(self, held: dict[str, dict], sent: list[dict], match: str, dedupe: bool, prefix: str) -> tuple[list, list]:
        created, existing = [], []
        for entry in sent:
            found = next((item for item in held.values() if dedupe and entry.get(match) and item.get(match) == entry.get(match)), None)
            if found is not None:
                existing.append(found)
                continue
            made = entry | {"id": f"{prefix}-{len(held) + 1}"}
            held[made["id"]] = made
            created.append(made)
        return created, existing

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/users/api_profile"):
            return httpx.Response(200, json={"id": "user-1", "team_id": f"team-{id(self)}", "email": "jo@acme.example"})
        body = json.loads(request.content)
        self.requests.append((path, body))
        if path.endswith("/accounts/bulk_create"):
            created, existing = self._create(self.accounts, body["accounts"], "domain", body["run_dedupe"], "acc")
            answer = {"created_accounts": created, "existing_accounts": existing}
        else:
            created, existing = self._create(self.contacts, body["contacts"], "email", body["run_dedupe"], "con")
            answer = {"created_contacts": created, "existing_contacts": existing}
        if self.die_at == len(self.requests):
            # Apollo has acted; its answer never arrives.
            raise RuntimeError("worker killed")
        return httpx.Response(200, json=answer)

    def sent_to(self, what: str) -> list[dict]:
        return [body for path, body in self.requests if path.endswith(f"/{what}/bulk_create")]


@pytest_asyncio.fixture
async def bench(as_worker, as_owner, monkeypatch):  # noqa: F811
    sent: list = []

    async def enqueue(queue, name, message, delay=None):
        sent.append((name, message, delay))

    monkeypatch.setattr(push.tasks, "enqueue", enqueue)
    crm = Crm()
    made = Bench(as_worker, await new_org(as_owner), Apollo("cid", "shh", transport=httpx.MockTransport(crm)), sent)
    made.apollo = crm
    await made.connect()
    return made


async def leads(as_owner, org_id: str, *made) -> str:  # noqa: F811
    search = await new_search(as_owner, org_id)
    async with as_owner() as session, session.begin():
        await PgLeads(session, org_id).add(search.id, list(made))
    return search.id


def business(name: str, domain: str | None, email: str | None = None):
    emails = [Contact(value=email, kind="generic", fetched="2026-09-23")] if email else []
    return site_lead(f"ov-{token()}", name=name, website=f"http://{domain}/" if domain else None, domain=domain, emails=emails)


async def links_of(bench) -> list:
    async with bench.scoped() as session:
        found = await session.execute(select(store.LINKS).where(store.LINKS.c.connection_id == bench.connection_id))
        return list(found.all())


async def test_a_push_creates_accounts_and_attaches_each_role_contact_to_its_own(bench, as_owner):  # noqa: F811
    chain = f"{token()}.com.au"
    search_id = await leads(
        as_owner, bench.org_id,
        business("Chain Sydney", chain, f"info@{chain}"), business("Chain Perth", chain), business("Joe's Pizza", None),
    )  # fmt: skip

    run_id = await bench.push({"search_id": search_id})

    run, items = await bench.run(run_id), await bench.items(run_id)
    assert (run.status, run.created_count, run.unchanged_count, run.failed_count) == ("succeeded", 3, 1, 0)
    # One account for the domain; the business with no domain goes in its own request with matching off.
    assert [(body["run_dedupe"], len(body["accounts"])) for body in bench.apollo.sent_to("accounts")] == [(True, 1), (False, 1)]
    matched = next(item for item in items if item.status == "unchanged")
    assert (matched.object_kind, matched.error_code) == ("company", "matched_existing")
    contact = bench.apollo.sent_to("contacts")[0]["contacts"][0]
    account_id = next(account["id"] for account in bench.apollo.accounts.values() if account.get("domain") == chain)
    assert contact["account_id"] == account_id and "first_name" not in contact and "last_name" not in contact
    assert sorted(link.last_error_code or "" for link in await links_of(bench)) == ["", "", "", "matched_existing"]


async def test_pushing_the_same_businesses_again_asks_apollo_nothing(bench, as_owner):  # noqa: F811
    domain = f"{token()}.com.au"
    search_id = await leads(as_owner, bench.org_id, business("Smile Dental", domain, f"info@{domain}"), business("Joe's Pizza", None))
    await bench.push({"search_id": search_id})
    asked = len(bench.apollo.requests)

    again = await bench.push({"search_id": search_id})

    run = await bench.run(again)
    assert (run.status, run.skipped_count, len(bench.apollo.requests), len(bench.apollo.accounts)) == ("succeeded", 3, asked, 2)


async def test_a_worker_killed_during_the_no_domain_request_leaves_it_unknown_and_never_sends_it_twice(bench, as_owner):  # noqa: F811
    domain = f"{token()}.com.au"
    search_id = await leads(as_owner, bench.org_id, business("Smile Dental", domain), business("Joe's Pizza", None))
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    # The request with a domain is answered; the worker dies on the second, the one with matching off.
    bench.apollo.die_at = 2
    with pytest.raises(RuntimeError):
        await bench.drain()
    assert {item.status for item in await bench.items(run_id)} == {"sending"} and len(bench.apollo.accounts) == 2

    # The queue redelivers the batch.
    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    # The one Apollo matches on its domain is sent again and comes back as existing; the other is not sent again.
    assert sorted(item.status for item in await bench.items(run_id)) == ["unchanged", "unknown"]
    assert [len(body["accounts"]) for body in bench.apollo.sent_to("accounts")] == [1, 1, 1]
    assert sum(account["name"] == "Joe's Pizza" for account in bench.apollo.accounts.values()) == 1
    assert (await bench.run(run_id)).status == "partial"


async def test_a_used_up_window_pauses_the_run_and_it_carries_on_when_the_window_reopens(bench, as_owner):  # noqa: F811
    clock = [0.0]
    # A ceiling of one request an hour.
    bench.crm.limits_for = lambda settings: (RateLimit(bucket="standard", max_requests=1, window_seconds=3600),)
    bench.runtime.limiter = ratelimit.VendorLimiter(ratelimit.MemoryWindows(lambda: clock[0]), share=1.0)
    domain = f"{token()}.com.au"
    search_id = await leads(as_owner, bench.org_id, business("Smile Dental", domain, f"info@{domain}"))
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)

    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    paused = await bench.run(run_id)
    assert (paused.status, paused.error_code) == ("paused", "quota_exhausted") and "carries on at" in paused.error_message
    # The account went; the contact was refused before it left, so it is still to send, not unknown.
    assert sorted((item.object_kind, item.status) for item in await bench.items(run_id)) == [("company", "created"), ("contact", "pending")]
    name, message, delay = bench.sent[-1]
    assert (name, message.batch_no, delay) == (push.RUN_BATCH, 0, 3600)

    clock[0] += 3600
    await bench.drain()

    done = await bench.run(run_id)
    assert (done.status, done.created_count, done.error_code) == ("succeeded", 2, None)
    assert len(bench.apollo.contacts) == 1


async def test_a_run_paused_for_its_owner_is_not_woken_by_a_late_message(bench, as_owner):  # noqa: F811
    domain = f"{token()}.com.au"
    search_id = await leads(as_owner, bench.org_id, business("Smile Dental", domain))
    run_id = await bench.start({"search_id": search_id})
    await push.plan(bench.org_id, run_id, bench.runtime)
    async with bench.scoped() as session, session.begin():
        await store.set_run(session, bench.org_id, run_id, status="paused", error_code="auth_expired")

    await push.run_batch(bench.org_id, run_id, 0, bench.runtime)

    assert (await bench.run(run_id)).status == "paused" and bench.apollo.requests == []


# The pasted-key mode, through the API

V2 = "/api/v2"


def key_request(**more) -> dict:
    return {"provider": "apollo", "label": "Our Apollo", "secret": {"api_key": "master-key-tail"}} | more


async def test_a_pasted_apollo_key_is_refused_while_the_mode_is_off(stack: Stack):  # noqa: F811
    stack.app.state.providers = {"apollo": Apollo("cid", "shh", transport=httpx.MockTransport(Crm()))}
    async with stack.client() as client:
        offered = (await client.get(f"{V2}/integrations", headers=KEY_A)).json()["data"][0]
        refused = await client.post(f"{V2}/connections", json=key_request(), headers=stack.session_headers(stack.admin))

    assert (offered["auth_kinds"], offered["secret_fields"], offered["acknowledgement"]) == (["oauth2"], [], None)
    assert error_code(refused) == (422, "validation_failed") and "secret" in refused.json()["error"]["fields"]


async def test_with_the_mode_on_a_key_connects_only_with_the_current_acknowledgement(stack: Stack):  # noqa: F811
    stack.app.state.providers = {"apollo": Apollo("cid", "shh", key_mode=True, transport=httpx.MockTransport(Crm()))}
    admin = stack.session_headers(stack.admin)
    async with stack.client() as client:
        offered = (await client.get(f"{V2}/integrations", headers=KEY_A)).json()["data"][0]
        unacknowledged = await client.post(f"{V2}/connections", json=key_request(), headers=admin)
        stale = await client.post(f"{V2}/connections", json=key_request(acknowledgement_version="apollo-key-2025"), headers=admin)
        created = await client.post(f"{V2}/connections", json=key_request(acknowledgement_version=KEY_ACKNOWLEDGEMENT_VERSION), headers=admin)
        planned = await client.patch(f"{V2}/connections/{created.json()['id']}", json={"settings": {"plan": "basic"}}, headers=admin)

    assert offered["auth_kinds"] == ["oauth2", "api_key"] and offered["acknowledgement"]["version"] == KEY_ACKNOWLEDGEMENT_VERSION
    assert [field["name"] for field in offered["secret_fields"]] == ["api_key"]
    assert error_code(unacknowledged) == (422, "validation_failed") and error_code(stale) == (422, "validation_failed")
    assert created.status_code == 201, created.text
    connection = created.json()
    assert (connection["auth_kind"], connection["credentials_hint"]) == ("api_key", "tail") and "master-key" not in created.text
    assert planned.json()["settings"]["plan"] == "basic"
    stored = await stack.scalar("SELECT acknowledgement ->> 'text_version' FROM connections WHERE id = :id", id=connection["id"])
    assert stored == KEY_ACKNOWLEDGEMENT_VERSION
