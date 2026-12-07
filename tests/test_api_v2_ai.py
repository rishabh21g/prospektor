"""The AI endpoints: the ICP job and the drafted email.

The app runs over storage fakes everywhere; the last tests need PROSPEKTOR_TEST_DATABASE_URL and are
skipped without it. The model is a FakeLLM on `app.state.ai_client`; nothing touches the network.
"""

import secrets
from types import SimpleNamespace

import pytest
from ai_fakes import FakeLLM
from api_v2_fixtures import KEY_A, KEY_B, Stack, error_code, lead, stack, wired  # noqa: F401  (`stack` is a fixture)

from prospektor.ai.llm import LLMTransient
from prospektor.core import credits
from prospektor.core.models import IcpSignals
from prospektor.interfaces.api_v2.routers import ai as ai_router
from prospektor.storage.redis import MemoryCoordination
from prospektor.tasks import IcpJobMessage

pytestmark = pytest.mark.asyncio
ICP_PATH = "/api/v2/ai/icp-from-site"
GOOD = {
    "subject": "implant bookings at smile dental",
    "body": "Hi, I saw you take implant bookings online.\n\nWould a short note help?",
    "facts_used": [1],
}
SEQUENCE = [{"step": n, "subject": f"note {n}", "body": "A short plain note.", "delay_days": 3} for n in (1, 2, 3)]


def draft_path(lead_id: str = "lead_1") -> str:
    return f"/api/v2/leads/{lead_id}/draft"


@pytest.fixture
def app(tmp_path):
    made = wired(tmp_path)
    made.app.state.ai_jobs = MemoryCoordination()
    made.app.state.ai_client = None
    return made


class Ledger:
    """Stands in for `prospektor.core.credits` in the router: a balance, and what was charged and counted."""

    InsufficientCredits = credits.InsufficientCredits

    def __init__(self, held: int = 10):
        self.held, self.charges, self.counted = held, [], []

    def load_costs(self):
        return SimpleNamespace(per_draft=1)

    async def balance(self, session, org_id):
        return SimpleNamespace(balance=self.held)

    async def charge_draft(self, session, org_id, lead_id, *, cost, request_id, actor_type, actor_id):
        self.charges.append((org_id, lead_id, cost, actor_type))
        self.held -= cost
        return cost

    async def record_usage(self, session, org_id, counts, **dimensions):
        self.counted.append(counts)


@pytest.fixture
def stored(monkeypatch):
    """One lead of org_a, `lead_1`, with the signals a score left; the AI counters land in `steps`."""
    known = lead("rec-1", website="https://smile.com.au").model_copy(update={
        "id": "lead_1", "site_text": "Smile Dental. Implants. Book online.", "icp_signals": IcpSignals(services=["implants"]),
    })  # fmt: skip
    ledger, steps = Ledger(), []

    async def get(session, org_id, lead_id):
        return SimpleNamespace(id=lead_id, search_id="srch_1") if (org_id, lead_id) == ("org_a", "lead_1") else None

    async def shape(session, org_id, rows):
        return rows

    class Leads:
        def __init__(self, session, org_id):
            pass

        async def get(self, search_id, lead_id):
            return known

    async def record_step(session, org_id, task, provider, model, used, **more):
        steps.append((org_id, task, provider, model, used.requests))

    monkeypatch.setattr(ai_router, "lead_reads", SimpleNamespace(get=get))
    monkeypatch.setattr(ai_router, "shape", shape)
    monkeypatch.setattr(ai_router, "PgLeads", Leads)
    monkeypatch.setattr(ai_router, "credits", ledger)
    monkeypatch.setattr(ai_router, "record_step", record_step)
    return SimpleNamespace(ledger=ledger, steps=steps, lead=known)


# --- ICP from a website --------------------------------------------------------------------------


async def test_a_job_is_queued_for_the_enrich_worker_and_read_back_by_its_org_only(app):
    async with app.client() as client:
        started = await client.post(ICP_PATH, json={"url": "smile.com.au"}, headers=KEY_A)
        job = started.json()
        mine = await client.get(f"{ICP_PATH}/{job['id']}", headers=KEY_A)
        theirs = await client.get(f"{ICP_PATH}/{job['id']}", headers=KEY_B)

    assert started.status_code == 202 and started.headers["location"].endswith(job["id"])
    assert job["id"].startswith("icp_") and (job["status"], job["url"], job["profile"]) == ("queued", "http://smile.com.au", None)
    assert "org_id" not in job
    [(queue, task, message)] = app.sent.messages
    assert (queue, task, message) == ("enrich", "ai.icp_from_site", IcpJobMessage(org_id="org_a", job_id=job["id"]))
    assert mine.json() == job and error_code(theirs) == (404, "not_found")


@pytest.mark.parametrize("url", ["http://localhost/", "ftp://smile.com.au", "facebook.com/smile"])
async def test_an_address_that_is_not_a_website_is_refused(app, url):
    async with app.client() as client:
        refused = await client.post(ICP_PATH, json={"url": url}, headers=KEY_A)
    assert error_code(refused) == (422, "validation_failed") and not app.sent.messages


async def test_without_redis_a_job_cannot_be_started(app):
    app.app.state.ai_jobs = None
    async with app.client() as client:
        answer = await client.post(ICP_PATH, json={"url": "smile.com.au"}, headers=KEY_A)
    assert error_code(answer) == (503, "unavailable")


async def test_an_unknown_field_is_refused(app):
    async with app.client() as client:
        refused = await client.post(ICP_PATH, json={"url": "smile.com.au", "pages": 50}, headers=KEY_A)
    assert error_code(refused) == (422, "validation_failed")


# --- the draft -----------------------------------------------------------------------------------


async def test_with_no_model_the_draft_is_the_free_template(app, stored):
    async with app.client() as client:
        answer = await client.post(draft_path(), json={"offer": "booking software", "sender_name": "Sam"}, headers=KEY_A)

    body = answer.json()
    assert answer.status_code == 200, answer.text
    assert (body["generated_by"], body["model"], body["credits_charged"], body["sequence"]) == ("template", None, 0, [])
    assert body["gate"]["passed"] and "Smile Dental" in body["body"] and body["body"].endswith("Sam")
    assert stored.ledger.charges == [("org_a", "lead_1", 0, "api_key")] and stored.ledger.counted == [{"drafts": 1}]
    assert stored.steps == []


async def test_the_model_draft_is_charged_and_its_tokens_counted(app, stored):
    model = FakeLLM(GOOD)
    app.app.state.ai_client = model
    async with app.client() as client:
        answer = await client.post(draft_path(), json={"tone": "warm", "offer": "booking software"}, headers=KEY_A)

    body = answer.json()
    assert (body["generated_by"], body["model"], body["credits_charged"]) == ("model", "fake-model", 1)
    assert body["facts_used"] == ["Business name: Smile Dental"] and body["gate"] == {"passed": True, "issues": []}
    assert set(body) == {"lead_id", "subject", "body", "facts_used", "gate", "generated_by", "model", "sequence", "credits_charged"}
    assert "Services listed on its site: implants" in model.calls[0]["prompt"] and "<tone>warm</tone>" in model.calls[0]["prompt"]
    assert stored.ledger.counted == [{"drafts": 1}, {"credits_spent": 1}]
    assert stored.steps == [("org_a", "draft", "fake", "fake-model", 1)]


async def test_a_sequence_costs_one_more_draft(app, stored):
    app.app.state.ai_client = FakeLLM(lambda system, prompt, nth: SEQUENCE if "three-email" in system else GOOD)
    async with app.client() as client:
        answer = await client.post(draft_path(), json={"sequence": True}, headers=KEY_A)

    body = answer.json()
    assert [step["step"] for step in body["sequence"]] == [1, 2, 3] and body["sequence"][0]["delay_days"] == 0
    assert body["credits_charged"] == 2 and stored.steps[0][-1] == 2


async def test_a_model_that_fails_gives_the_free_template(app, stored):
    app.app.state.ai_client = FakeLLM(LLMTransient("overloaded"))
    async with app.client() as client:
        answer = await client.post(draft_path(), json={}, headers=KEY_A)
    assert (answer.json()["generated_by"], answer.json()["credits_charged"]) == ("template", 0)


async def test_too_few_credits_is_402_before_the_model_is_asked(app, stored):
    model = FakeLLM(GOOD)
    app.app.state.ai_client = model
    stored.ledger.held = 1
    async with app.client() as client:
        short = await client.post(draft_path(), json={"sequence": True}, headers=KEY_A)
    assert error_code(short) == (402, "insufficient_credits") and short.json()["error"]["details"] == {"balance": 1, "needed": 2}
    assert model.calls == [] and stored.ledger.charges == []


async def test_another_orgs_lead_is_404(app, stored):
    async with app.client() as client:
        missing = await client.post(draft_path("lead_1"), json={}, headers=KEY_B)
        unknown = await client.post(draft_path("lead_9"), json={}, headers=KEY_A)
    assert error_code(missing) == error_code(unknown) == (404, "not_found")


# --- on Postgres ---------------------------------------------------------------------------------


async def test_pg_a_draft_charges_the_ledger_and_counts_its_tokens(stack: Stack):  # noqa: F811
    tag = secrets.token_hex(4)
    _, [lead_id] = await stack.seed_search(stack.org_a, [lead(f"draft-{tag}", website=f"https://draft-{tag}.com.au")])
    async with stack.owner() as session, session.begin():
        await credits.grant(session, stack.org_a, 5, reason="test")
    stack.app.state.ai_client = FakeLLM(GOOD)
    member = stack.session_headers(stack.member)
    async with stack.client() as client:
        drafted = await client.post(draft_path(lead_id), json={}, headers=member)
        theirs = await client.post(draft_path(lead_id), json={}, headers={"Authorization": "Bearer pk_live_b_rw"})

    assert drafted.status_code == 200, drafted.text
    assert drafted.json()["credits_charged"] == 1 and error_code(theirs) == (404, "not_found")
    charged = await stack.scalar(
        "SELECT sum(-delta) FROM credit_ledger WHERE org_id = :org AND metric = 'draft' AND ref_id = :lead", org=stack.org_a, lead=lead_id
    )
    tokens = await stack.scalar(
        "SELECT sum(value) FROM usage_counters WHERE org_id = :org AND metric = 'ai_input_tokens' AND source = 'draft:fake/fake-model'",
        org=stack.org_a,
    )
    assert (charged, tokens) == (1, 100)


async def test_pg_with_no_model_a_draft_is_free(stack: Stack):  # noqa: F811
    _, [lead_id] = await stack.seed_search(stack.org_a, [lead(f"free-{secrets.token_hex(4)}")])
    stack.app.state.ai_client = None
    async with stack.client() as client:
        drafted = await client.post(draft_path(lead_id), json={"offer": "bookings"}, headers=stack.session_headers(stack.member))
    assert (drafted.json()["generated_by"], drafted.json()["credits_charged"]) == ("template", 0)
    assert await stack.scalar("SELECT count(*) FROM credit_ledger WHERE org_id = :org AND metric = 'draft'", org=stack.org_a) == 0
