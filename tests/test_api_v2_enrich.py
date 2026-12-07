"""The single-record lookup.

The pure parts and the refusals run anywhere. The lookup itself needs PROSPEKTOR_TEST_DATABASE_URL and
is skipped without it. No network: the worker's crawl is a fake site crawler, its signal a dict.
"""

import json
import secrets
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from api_v2_fixtures import FAKE_MEMBER, KEY_A, Stack, error_code, stack, wired  # noqa: F401  (`stack` is a fixture)
from sqlalchemy import text

from prospektor.core import credits
from prospektor.core.models import Found, SiteResult
from prospektor.interfaces.api_v2 import enrichment
from prospektor.interfaces.api_v2.routers import enrich
from prospektor.interfaces.api_v2.schemas.enrich import EnrichRequest
from prospektor.storage.caches import PgSiteCache
from prospektor.storage.suppression_store import NewEntry, add_entries, parse
from prospektor.tasks import SiteCrawlMessage

pytestmark = pytest.mark.asyncio
PATH = "/api/v2/enrich/company"
FETCHED = datetime(2026, 10, 8, 9, 0, tzinfo=UTC)


def cached_row(status: str = "ok", **more) -> SimpleNamespace:
    emails = [
        {"value": "Amy.Jones@Smile.com.au", "page": "https://smile.com.au/team"},
        {"value": "info@smile.com.au", "page": "https://smile.com.au/contact"},
        {"value": "info@smile.com.au", "page": "https://smile.com.au/"},
        {"value": "gone@smile.com.au", "page": "https://smile.com.au/"},
    ]
    phones = [{"value": "(02) 9999 0000", "page": "https://smile.com.au/"}, {"value": "+61 2 9999 0000", "page": "https://smile.com.au/contact"}]
    fields = dict(status=status, emails=emails, phones=phones, fetched_at=FETCHED, final_url=None, url_key="https://smile.com.au")
    return SimpleNamespace(**fields | more)


# Pure


async def test_the_site_a_request_names_is_its_registered_domain():
    assert enrichment.site_of(EnrichRequest(domain="Smile.com.au")) == "smile.com.au"
    assert enrichment.site_of(EnrichRequest(website="https://www.smile.com.au/contact?x=1")) == "smile.com.au"
    assert enrichment.site_of(EnrichRequest(domain="smile.com.au", website="http://shop.smile.com.au")) == "smile.com.au"
    assert enrichment.request_id("smile.com.au") == enrichment.request_id("smile.com.au") != enrichment.request_id("other.com")


@pytest.mark.parametrize(
    "asked, field",
    [
        ({}, "domain"),
        ({"name": "Smile Dental"}, "domain"),
        ({"domain": "facebook.com"}, "domain"),
        ({"website": "http://169.254.169.254/latest"}, "website"),
        ({"domain": "localhost"}, "domain"),
        ({"domain": "smile.com.au", "website": "https://other.com"}, "website"),
    ],
)
async def test_a_request_that_names_no_site_of_a_business_is_refused(asked: dict, field: str):
    with pytest.raises(enrichment.NoSite) as refused:
        enrichment.site_of(EnrichRequest(**asked))

    assert refused.value.field == field


async def test_the_answer_has_every_key_drops_personal_and_suppressed_addresses_and_flattens_the_best():
    asked = EnrichRequest(domain="smile.com.au", country="au")

    result = enrichment.result_of(cached_row(), "smile.com.au", asked, keep_email=lambda email: not email.startswith("gone@"), cached=True, credits_charged=1)
    with_people = enrichment.result_of(cached_row(), "smile.com.au", asked.model_copy(update={"include_personal": True}), keep_email=lambda _: True, cached=False)

    body = json.loads(result.model_dump_json())
    assert set(body) == {"status", "matched", "company", "emails", "phones", "best_email", "best_phone", "crawl_status", "sources", "credits_charged", "cached"}
    assert set(body["company"]) == {"name", "domain", "website", "category", "address", "locality", "postcode", "region", "country", "lat", "lng", "socials"}
    assert (body["status"], body["matched"], body["cached"], body["credits_charged"]) == ("ok", True, True, 1)
    assert [(email["value"], email["kind"], email["source"]) for email in body["emails"]] == [("info@smile.com.au", "generic", "site_crawl")]
    assert (body["best_email"], body["best_phone"]) == ("info@smile.com.au", "+61299990000")
    assert [phone["value"] for phone in body["phones"]] == ["+61299990000"]
    assert body["company"] == {"name": None, "domain": "smile.com.au", "website": "https://smile.com.au", "category": None, "address": None,
                               "locality": None, "postcode": None, "region": None, "country": None, "lat": None, "lng": None, "socials": []}  # fmt: skip
    assert body["sources"] == [{"source": "site_crawl", "fetched_at": "2026-10-08T09:00:00Z"}]
    assert [email.value for email in with_people.emails][0] == "amy.jones@smile.com.au" and with_people.best_email == "amy.jones@smile.com.au"


async def test_a_site_that_refused_is_blocked_and_one_that_cannot_be_read_is_not_found_with_the_same_keys():
    asked = EnrichRequest(domain="smile.com.au")

    blocked = enrichment.result_of(cached_row("robots", emails=[], phones=[]), "smile.com.au", asked, keep_email=lambda _: True, cached=False)
    missing = enrichment.not_found("smile.com.au")

    assert (blocked.status, blocked.crawl_status, blocked.matched, blocked.best_email) == ("blocked", "robots", True, None)
    assert (missing.status, missing.matched, missing.credits_charged, missing.sources) == ("not_found", False, 0, [])
    assert set(missing.model_dump()) == set(blocked.model_dump())


async def test_the_wait_for_the_worker_ends_on_its_signal_or_when_the_budget_runs_out(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(enrich, "POLL_S", 0.01)

    class Signals:
        def __init__(self, after: int, said: str):
            self.asks, self.after, self.said = 0, after, said

        async def get(self, key: str) -> str | None:
            self.asks += 1
            return self.said if self.asks > self.after else None

    assert await enrich._crawled(Signals(2, '{"status": "ok"}'), "k", 1.0) == "ok"
    assert await enrich._crawled(Signals(0, "not json"), "k", 1.0) == "error"
    assert await enrich._crawled(Signals(10_000, ""), "k", 0.03) is None


# Through the app, over fakes: what is refused before any work


async def test_who_may_call_and_what_is_refused_before_any_work(tmp_path):
    made = wired(tmp_path)
    member = made.session_headers(FAKE_MEMBER)
    async with made.client() as client:
        anonymous = await client.post(PATH, json={"domain": "smile.com.au"})
        without_scope = await client.post(PATH, json={"domain": "smile.com.au"}, headers=KEY_A)
        nothing = await client.post(PATH, json={}, headers=member)
        shared_host = await client.get(PATH, params={"website": "https://facebook.com/smile"}, headers=member)
        unknown_field = await client.post(PATH, json={"domain": "smile.com.au", "lead_id": "x"}, headers=member)
        verify = await client.post(PATH, json={"domain": "smile.com.au", "verify": True}, headers=member)
        find = await client.get(PATH, params={"domain": "smile.com.au", "find_emails": "true"}, headers=member)

    assert anonymous.status_code == 401
    assert error_code(without_scope) == (403, "insufficient_scope") and without_scope.json()["error"]["details"] == {"required": "enrich"}
    assert error_code(nothing) == (422, "validation_failed") and "domain" in nothing.json()["error"]["fields"]
    assert error_code(shared_host) == (422, "validation_failed") and error_code(unknown_field) == (422, "validation_failed")
    assert error_code(verify) == (503, "feature_unavailable") and verify.json()["error"]["details"] == {"feature": "verification"}
    assert error_code(find) == (503, "feature_unavailable") and find.json()["error"]["details"] == {"feature": "email_finding"}
    assert made.sent.messages == []


# On Postgres


class Worker:
    """`worker-crawl` for one message: writes `site_cache` as the crawl role would and leaves the signal."""

    def __init__(self, stack: Stack, site: SiteResult | None):  # noqa: F811
        self.stack, self.site, self.signals = stack, site, {}

    async def get(self, key: str) -> str | None:
        await self.deliver()
        return self.signals.get(key)

    async def deliver(self) -> None:
        for _, name, message in self.stack.sent.messages:
            assert name == "crawl.site" and isinstance(message, SiteCrawlMessage)
            status = "error"
            if self.site is not None:
                async with self.stack.owner() as session, session.begin():
                    await PgSiteCache(session).put(self.site.model_copy(update={"url": f"https://{message.domain}/"}))
                status = self.site.status
            self.signals[enrich.RESULT_KEY.format(request_id=message.request_id)] = json.dumps({"status": status})
        self.stack.sent.messages.clear()


SITE = SiteResult(
    url="", status="ok", pages=2,
    emails=[Found(value="info@x", page="https://x/", method="mailto"), Found(value="blocked@x", page="https://x/", method="text")],
    phones=[Found(value="+61 2 9999 0000", page="https://x/", method="tel")],
)  # fmt: skip


async def grant(stack: Stack, org_id: str, amount: int) -> None:  # noqa: F811
    async with stack.owner() as session, session.begin():
        await credits.grant(session, org_id, amount, reason="test")


async def balance(stack: Stack, org_id: str) -> int:  # noqa: F811
    async with stack.owner() as session:
        return (await credits.balance(session, org_id)).balance


async def test_a_lookup_crawls_once_charges_once_a_day_and_keeps_orgs_apart(stack: Stack, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    monkeypatch.setattr(enrich, "POLL_S", 0.01)
    domain = f"enrich-{secrets.token_hex(4)}.com.au"
    site = SITE.model_copy(update={"emails": [Found(value=f"info@{domain}", page="p", method="mailto"), Found(value=f"gone@{domain}", page="p", method="text")]})
    stack.app.state.enrich_signals = Worker(stack, site)
    member = stack.session_headers(stack.member)
    await grant(stack, stack.org_a, 3)
    before = await balance(stack, stack.org_a)
    async with stack.owner() as session, session.begin():
        kind, digest = parse(f"gone@{domain}")
        await add_entries(session, stack.org_a, [NewEntry(kind=kind, value_hash=digest)], source="manual")
    async with stack.client() as client:
        first = await client.post(PATH, json={"domain": domain, "country": "AU"}, headers=member)
        again = await client.get(PATH, params={"website": f"https://www.{domain}/contact"}, headers=member)

    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["status"], body["matched"], body["cached"], body["credits_charged"]) == ("ok", True, False, 1)
    assert (body["best_email"], body["best_phone"]) == (f"info@{domain}", "+61299990000")
    assert [email["value"] for email in body["emails"]] == [f"info@{domain}"]
    assert (again.json()["cached"], again.json()["credits_charged"], again.json()["best_email"]) == (True, 0, f"info@{domain}")
    assert await balance(stack, stack.org_a) == before - 1
    charged = await stack.scalar("SELECT count(*) FROM credit_ledger WHERE org_id = :org AND ref_type = 'enrich' AND ref_id = :d", org=stack.org_a, d=domain)
    calls = await stack.scalar("SELECT sum(value) FROM usage_counters WHERE org_id = :org AND metric = 'enrich_calls'", org=stack.org_a)
    assert (charged, calls) == (1, 2)
    # Nothing of the request is kept: no lead and no search.
    assert await stack.scalar("SELECT count(*) FROM leads WHERE org_id = :org AND domain = :d", org=stack.org_a, d=domain) == 0


async def test_no_credits_is_402_a_dead_site_is_free_and_a_slow_crawl_is_202_then_ok(stack: Stack, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    monkeypatch.setattr(enrich, "POLL_S", 0.01)
    domain = f"enrich-{secrets.token_hex(4)}.com.au"
    member = stack.session_headers(stack.member)
    async with stack.owner() as session, session.begin():
        await session.execute(text("UPDATE orgs SET credit_balance = 0 WHERE id = :org"), {"org": stack.org_a})
    async with stack.client() as client:
        broke = await client.post(PATH, json={"domain": domain}, headers=member)
        await grant(stack, stack.org_a, 2)
        stack.app.state.enrich_signals = Worker(stack, None)
        dead = await client.post(PATH, json={"domain": domain}, headers=member)

        slow = f"slow-{domain}"
        stack.app.state.enrich_signals = SimpleNamespace(get=lambda key: _nothing())
        stack.settings.enrich_sync_seconds = 0.05
        pending = await client.post(PATH, json={"domain": slow}, headers=member)
        async with stack.owner() as session, session.begin():
            await PgSiteCache(session).put(SITE.model_copy(update={"url": f"https://{slow}/"}))
        done = await client.post(PATH, json={"domain": slow, "max_age_days": 1}, headers=member)

    assert error_code(broke) == (402, "insufficient_credits") and broke.json()["error"]["details"] == {"balance": 0, "needed": 1}
    assert (dead.status_code, dead.json()["status"], dead.json()["credits_charged"]) == (200, "not_found", 0)
    assert (pending.status_code, pending.json(), pending.headers["retry-after"]) == (202, {"status": "pending", "retry_after": 5}, "5")
    assert (done.json()["status"], done.json()["cached"], done.json()["credits_charged"]) == ("ok", True, 1)
    # Two granted onto a balance of zero, one spent on the slow site; the dead one was free.
    assert await balance(stack, stack.org_a) == 1


async def _nothing() -> None:
    return None


async def test_a_suppressed_site_answers_not_found_without_a_crawl_or_a_charge(stack: Stack):  # noqa: F811
    domain = f"enrich-{secrets.token_hex(4)}.com.au"
    await grant(stack, stack.org_a, 1)
    before = await balance(stack, stack.org_a)
    async with stack.owner() as session, session.begin():
        await PgSiteCache(session).put(SITE.model_copy(update={"url": f"https://{domain}/"}))
        kind, digest = parse(domain)
        await add_entries(session, stack.org_a, [NewEntry(kind=kind, value_hash=digest)], source="manual")
    async with stack.client() as client:
        answer = await client.post(PATH, json={"domain": domain}, headers=stack.session_headers(stack.member))

    assert (answer.status_code, answer.json()["status"], answer.json()["emails"]) == (200, "not_found", [])
    assert await balance(stack, stack.org_a) == before and stack.sent.messages == []


async def test_the_worker_crawls_a_domains_home_page_into_the_cache_and_signals_the_request(stack: Stack):  # noqa: F811
    """`crawl.site` on `worker-crawl`, with a fake site crawler and an in-memory key store."""
    from prospektor.workers import crawl as worker

    domain = f"enrich-{secrets.token_hex(4)}.com.au"
    kept: dict[str, str] = {}

    class Keys:
        async def put(self, key: str, value: str, ttl_ms: int) -> None:
            kept[key] = value

    class Lock:
        async def acquire(self, key: str, owner: str) -> bool:
            return True

        async def release(self, key: str, owner: str) -> None:
            return None

    async def site_crawler(url, fetcher, robots, delay):
        return SITE.model_copy(update={"url": url})

    gate = SimpleNamespace(starved=False)
    runtime = SimpleNamespace(
        url_lock=Lock(), keys=Keys(), gate=SimpleNamespace(for_task=lambda: gate), make_fetcher=lambda gate: None,
        crawl_sessions=stack.owner, sessions=stack.owner, crawl_site=site_crawler,
    )  # fmt: skip
    message = SiteCrawlMessage(org_id=stack.org_a, domain=domain, reason="enrich", request_id="req1")

    status = await worker.crawl_for_lookup(message, runtime)  # type: ignore[arg-type]

    assert status == "ok" and json.loads(kept["pk:enrich:res:req1"]) == {"url_key": f"https://{domain}", "status": "ok"}
    async with stack.owner() as session:
        from prospektor.storage.caches import site_of_domain

        row = await site_of_domain(session, domain, since=datetime.now(UTC) - timedelta(days=1), now=datetime.now(UTC))
    assert row is not None and row.status == "ok" and row.pages == 2
