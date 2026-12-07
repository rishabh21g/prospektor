"""How the `worker-enrich` handlers treat their providers: the output cap, the gate, the circuit flag,
a refused key and a rate limit. The task protocol and Postgres are replaced by a small fake context;
`tests/test_worker_enrich_pg.py` runs the same handlers on a database.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from types import SimpleNamespace

import anthropic
import httpx
import pytest
from test_ai import FakeClient, api_error
from test_enrich_waterfall import FOUND, FakeFinder, MemoryFinds, crawled
from test_pipeline import FakeVerifier
from test_stages import SEARCH, MemoryVerifications, dataset_lead, make_ports

from prospektor.ai.icp import HEURISTIC_LABEL, score_leads
from prospektor.ai.llm import LLMTransient
from prospektor.ai.outreach import suggest_outreach
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.pipeline.ports import AiSteps
from prospektor.pipeline.verification import EmailChecker
from prospektor.storage.protocol import TaskKey
from prospektor.storage.redis import MemoryCoordination
from prospektor.tasks.limits import Busy, ProviderGate, circuit_key
from prospektor.verify.provider import VerifierRejected
from prospektor.workers import enrich as worker
from prospektor.workers import providers
from prospektor.workers.stage import Defer

ICP = "implant clinics"
SCORED = {"score": 80, "reasons": ["offers implants"], "signals": {}}
OPENER = {"angle": "Implant bookings", "opener": "Hi, I saw you offer implants."}
TEXT = "We do implants. Book online."


def rate_limited():
    response = httpx.Response(429, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    return anthropic.RateLimitError("slow down", response=response, body=None)


class Down:
    """A rate limiter whose Redis cannot answer."""

    async def take(self, buckets, cost=1):
        raise ConnectionError("redis is down")


@dataclass
class FakeRuntime:
    keys: MemoryCoordination = field(default_factory=MemoryCoordination)
    limiter: object = field(default_factory=MemoryRateLimiter)
    gates: dict = field(default_factory=dict)
    ai: object = lambda: None
    verifier: object = lambda: None
    finder: object = lambda: None
    source_http: object = lambda: None


class FakeContext:
    """One claimed task over in-memory ports. `ports()` mirrors `storage.ports.build_ports`."""

    def __init__(self, tmp_path, search, *leads, stage="score", attempts=1, **runtime):
        self.runtime = FakeRuntime(**runtime)
        self.search = search
        self.session = None
        self.org_id, self.search_id, self.lead_id = "org_1", search.id, "1"
        self.key = TaskKey(search_id=search.id, lead_id="1", stage=stage, org_id="org_1", queue="enrich")
        self.held = SimpleNamespace(attempts=attempts, max_attempts=3, key=self.key)
        self.claims: list[tuple[str, int]] = []
        self.recorded: list[tuple[str, int]] = []
        self.verifications = MemoryVerifications()
        self._ports = make_ports(tmp_path)
        asyncio.run(self._ports.leads.add(search.id, list(leads)))

    async def ports(self, *, verifier=None, ai=None):
        from dataclasses import replace

        emails = EmailChecker(verifier, self.verifications, retry_delay=0) if verifier else None
        return replace(self._ports, emails=emails, ai=ai)

    def lead(self):
        return asyncio.run(self._ports.leads.get(self.search.id, "1"))

    @property
    def events(self):
        return self._ports.events.events


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    class Repo:
        def __init__(self, session, org_id):
            pass

        async def load(self, search_id):
            return _current.search

    async def claim(ctx, metric, units):
        ctx.claims.append((metric, units))
        return True

    monkeypatch.setattr(worker, "SearchRepo", Repo)
    async def record_ai(ctx, step, outcome):
        ctx.recorded.append((step, outcome.usage.tokens.requests))

    monkeypatch.setattr(worker, "_claim", claim)
    monkeypatch.setattr(worker, "_record_ai", record_ai)
    monkeypatch.setattr(worker, "PgFinderCache", lambda session: _finds)
    providers.get_enrich_settings.cache_clear()
    yield
    providers.get_enrich_settings.cache_clear()


_current: FakeContext | None = None
_finds = MemoryFinds()


def context(*args, **kwargs) -> FakeContext:
    global _current, _finds
    _current, _finds = FakeContext(*args, **kwargs), MemoryFinds()
    return _current


def scoring(tmp_path, reply, *, attempts=1, **runtime):
    client = FakeClient(reply)
    # As the runtime binds it: a rate limit is the task's to retry, not the heuristic's to answer.
    steps = AiSteps(client=client, score=partial(score_leads, transient_fallback=False), outreach=suggest_outreach)
    search = SEARCH.model_copy(update={"icp": ICP})
    ctx = context(tmp_path, search, dataset_lead(site_text=TEXT), attempts=attempts, ai=lambda: steps, **runtime)
    return ctx, client


# Score and opener


def test_a_score_is_one_capped_call_through_the_gate_and_its_opener_follows(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: SCORED)
    done = asyncio.run(worker._score(ctx))

    assert [call["max_tokens"] for call in client.calls] == [600]
    assert (ctx.lead().icp_score, ctx.lead().icp_reasons) == (80, ["offers implants"])
    assert ctx.recorded == [("score", 1)]
    assert (done.result["usage"]["done"], done.result["usage"]["failed"]) == (1, {})
    assert [(task.stage, task.lead_id) for task in done.successors] == [("opener", "1")]
    assert list(ctx.runtime.gates) == ["anthropic"]

    client._reply = lambda prompt, nth: OPENER
    ctx.key = ctx.key.model_copy(update={"stage": "opener"})
    drafted = asyncio.run(worker._opener(ctx))
    assert ctx.lead().outreach_opener == OPENER["opener"] and drafted.result["usage"]["done"] == 1
    # Scored and drafted once: a repeat of either task calls nothing.
    asyncio.run(worker._score(ctx)), asyncio.run(worker._opener(ctx))
    assert len(client.calls) == 2


def test_the_output_cap_is_configuration(tmp_path, monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_AI_MAX_TOKENS", "300")
    ctx, client = scoring(tmp_path, lambda prompt, nth: SCORED)
    asyncio.run(worker._score(ctx))
    assert client.calls[0]["max_tokens"] == 300


def test_a_refused_key_opens_the_circuit_and_later_tasks_do_not_call(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: api_error(401))
    done = asyncio.run(worker._score(ctx))

    assert done.result == {"unavailable": "scoring_unavailable"} and not done.successors
    assert ctx.lead().icp_score is None and len(client.calls) == 1
    assert asyncio.run(ctx.runtime.keys.get(circuit_key("anthropic"))) == "LLMRefused"

    again = asyncio.run(worker._score(ctx))
    opener = asyncio.run(worker._opener(ctx))
    assert again.result == opener.result == {"unavailable": "scoring_unavailable"} and len(client.calls) == 1


def test_a_rate_limit_is_retried_by_the_task_and_on_the_last_attempt_the_lead_stays_unscored(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: rate_limited())
    with pytest.raises(LLMTransient):
        asyncio.run(worker._score(ctx))
    assert asyncio.run(ctx.runtime.keys.get(circuit_key("anthropic"))) is None

    ctx, client = scoring(tmp_path, lambda prompt, nth: api_error(500), attempts=3)
    done = asyncio.run(worker._score(ctx))
    assert list(done.result["usage"]["failed"]) == ["1"] and not done.successors and ctx.lead().icp_score is None


def test_an_invalid_answer_twice_gives_the_heuristic_score_without_a_retry_of_the_task(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: {"score": 150, "reasons": ["x"], "signals": {}})
    done = asyncio.run(worker._score(ctx))
    assert len(client.calls) == 2 and list(done.result["usage"]["failed"]) == ["1"]
    assert "unavailable" not in done.result and ctx.lead().icp_reasons[0] == HEURISTIC_LABEL
    # The heuristic is not the billable unit: only a model's answer is.
    assert (done.result["usage"]["done"], done.result["usage"]["heuristic"]) == (0, 1)


def test_a_model_bucket_that_cannot_be_read_puts_the_task_back_without_calling(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: SCORED, limiter=Down())
    with pytest.raises(Defer) as deferred:
        asyncio.run(worker._score(ctx))
    assert client.calls == [] and deferred.value.delay > timedelta(0)


def test_scoring_not_asked_for_or_with_no_key_is_left_out(tmp_path):
    ctx, client = scoring(tmp_path, lambda prompt, nth: SCORED)
    ctx.search = SEARCH
    assert asyncio.run(worker._score(ctx)).result["usage"]["requests"] == 0

    ctx = context(tmp_path, SEARCH.model_copy(update={"icp": ICP}), dataset_lead(site_text=TEXT))
    done = asyncio.run(worker._score(ctx))
    assert done.result["usage"]["requests"] == 0 and "unavailable" not in done.result and client.calls == []


# Enrich


class NamedVerifier(FakeVerifier):
    name = "millionverifier"


def enriching(tmp_path, lead, verifier, **search_fields):
    search = SEARCH.model_copy(update=search_fields)
    return context(tmp_path, search, lead, stage="enrich", verifier=lambda: verifier)


def test_enrich_verifies_through_the_gate_and_stores_what_settlement_charges_from(tmp_path):
    verifier = NamedVerifier({"info@smile.com.au": "ok"})
    ctx = enriching(tmp_path, dataset_lead(), verifier, verify=True)
    done = asyncio.run(worker._enrich(ctx))

    assert verifier.asked == ["info@smile.com.au"] and ctx.claims == [("verified_email", 1)]
    assert done.result["billable_emails"] == ["info@smile.com.au"] and done.result["verify_skipped_budget"] == 0
    assert "unavailable" not in done.result and list(ctx.runtime.gates) == ["millionverifier"]
    assert ctx.lead().emails[0].verification == "ok"


def test_a_refused_verifier_opens_the_circuit_and_the_next_task_skips_verification(tmp_path):
    class Refusing(NamedVerifier):
        async def verify(self, email):
            self.asked.append(email)
            raise VerifierRejected("insufficient credits")

    verifier = Refusing({})
    ctx = enriching(tmp_path, dataset_lead(), verifier, verify=True)
    done = asyncio.run(worker._enrich(ctx))

    assert done.result["unavailable"] == "verifier_unavailable" and done.result["billable_emails"] == []
    assert asyncio.run(ctx.runtime.keys.get(circuit_key("millionverifier"))) == "insufficient credits"
    assert [event.type for event in ctx.events] == ["source.skipped"]

    again = asyncio.run(worker._enrich(ctx))
    # No call, no claim: the MX answer is still written, and the search will end `partial`.
    assert verifier.asked == ["info@smile.com.au"] and ctx.claims == [("verified_email", 1)]
    assert again.result["unavailable"] == "verifier_unavailable" and ctx.lead().emails[0].mx is True


def test_a_verifier_bucket_that_cannot_be_read_puts_the_task_back(tmp_path):
    verifier = NamedVerifier({})
    search = SEARCH.model_copy(update={"verify": True})
    ctx = context(tmp_path, search, dataset_lead(), stage="enrich", verifier=lambda: verifier, limiter=Down())
    with pytest.raises(Defer):
        asyncio.run(worker._enrich(ctx))
    assert verifier.asked == []


def test_with_no_verifier_configured_verification_is_left_out(tmp_path):
    ctx = context(tmp_path, SEARCH.model_copy(update={"verify": True}), dataset_lead(), stage="enrich")
    done = asyncio.run(worker._enrich(ctx))
    assert "unavailable" not in done.result and ctx.claims == []
    assert (ctx.lead().emails[0].mx, ctx.lead().emails[0].verification) == (True, None)


def test_enrich_asks_a_registered_finder_and_is_followed_by_the_score(tmp_path):
    verifier, finder = NamedVerifier({FOUND: "ok"}), FakeFinder()
    search = SEARCH.model_copy(update={"find_emails": True, "icp": ICP})
    ctx = context(
        tmp_path, search, crawled(), stage="enrich", verifier=lambda: verifier, finder=lambda: finder
    )
    done = asyncio.run(worker._enrich(ctx))

    assert finder.asked == ["smile.com.au"] and verifier.asked == [FOUND]
    assert done.result["found_emails"] == [FOUND] and done.result["billable_emails"] == []
    assert ctx.claims == [("found_email", 1)] and sorted(ctx.runtime.gates) == ["icypeas", "millionverifier"]
    assert [(e.value, e.source, e.verification) for e in ctx.lead().emails] == [(FOUND, "icypeas", "ok")]
    assert [task.stage for task in done.successors] == ["score"]


def test_find_emails_with_no_finder_or_no_verifier_changes_nothing(tmp_path):
    search = SEARCH.model_copy(update={"find_emails": True})
    finder = FakeFinder()
    for wiring in ({"verifier": lambda: NamedVerifier({})}, {"finder": lambda: finder}):
        ctx = context(tmp_path, search, crawled(), stage="enrich", **wiring)
        done = asyncio.run(worker._enrich(ctx))
        assert done.result["found_emails"] == [] and not done.result["finder_tried"] and ctx.claims == []
    assert finder.asked == []


# The wrappers


def test_a_gated_verifier_reads_as_no_answer_when_its_call_is_put_off():
    gated = providers.GatedVerifier(NamedVerifier({}), ProviderGate("millionverifier", Down(), per_second=1, concurrency=1))
    checker = EmailChecker(gated, MemoryVerifications(), retry_delay=0)
    answer = asyncio.run(checker.check("info@smile.com.au"))
    assert (answer.status, answer.origin) == ("unknown", "failed") and isinstance(gated.busy, Busy)
    assert gated.name == "millionverifier"


def test_the_graph_gives_a_crawled_lead_without_an_address_an_enrich_only_when_the_finder_was_asked_for():
    from prospektor.workers import graph

    finding = SEARCH.model_copy(update={"find_emails": True})
    stages = lambda search, **facts: [task.stage for task in graph.after_merge(search, "1", **facts)]  # noqa: E731
    assert stages(SEARCH, has_emails=False) == []
    assert stages(finding, has_emails=False) == ["enrich"]
    assert stages(finding.model_copy(update={"crawl": False}), has_emails=False) == []
    assert stages(SEARCH, has_emails=True) == ["enrich"]


def test_no_finder_is_registered_by_default():
    """There is no finder client: a worker's runtime answers that none is there."""
    from prospektor.workers.runtime import Runtime

    assert Runtime.__dataclass_fields__["finder"].default() is None
