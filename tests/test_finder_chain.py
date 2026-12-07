"""The finder chain: providers asked cheapest first until the stop condition is met, each
behind its own gate and circuit, and the pattern guess that only a verifier's `ok` can attach.
"""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest
from test_enrich_waterfall import FINDING, FOUND, TODAY, FakeFinder, MemoryFinds, Pool, crawled, emails_of
from test_pipeline import FakeVerifier
from test_stages import MemoryVerifications, make_ports
from test_worker_providers import NamedVerifier, context, no_database  # noqa: F401  (fixture: no database)

from prospektor.core.emails import email_kind
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.pipeline.chain import GUESSED_LOCALS, PATTERN_GUESS, PatternGuess, cheapest_first, links, names
from prospektor.pipeline.finding import DomainFinder
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.verification import EmailChecker
from prospektor.sources.errors import SourceRejected
from prospektor.sources.live.hunter import HunterFinder
from prospektor.sources.live.icypeas import IcypeasFinder
from prospektor.storage.redis import MemoryCoordination
from prospektor.tasks.limits import Circuit, ProviderGate, circuit_key
from prospektor.workers import enrich as worker
from prospektor.workers import finders, providers

DOMAIN = "smile.com.au"
OTHER = "office@smile.com.au"
VERIFIED_ONLY = FINDING.model_copy(update={"only_verified": True, "verify": True})


def named(name, known=None):
    finder = FakeFinder({} if known is None else {DOMAIN: known})
    finder.name = name
    return finder


def run(tmp_path, chain, search=FINDING, *, statuses=None, pool=None, cache=None, times=1, verifier=True):
    """One crawled lead with no address through enrich, with these finders as its chain."""
    asked = FakeVerifier({FOUND: "ok"} if statuses is None else statuses)
    cache = MemoryFinds() if cache is None else cache

    def link(finder):
        if getattr(finder, "guessed", False):
            return finder
        return DomainFinder(finder, cache, ctx=None, today=lambda: TODAY)

    async def go():
        ports = make_ports(
            tmp_path,
            emails=EmailChecker(asked, MemoryVerifications(), retry_delay=0) if verifier else None,
            finder=tuple(link(finder) for finder in chain),
            claim=pool.claim if pool else None,
        )
        await ports.leads.add(search.id, [crawled()])
        return ports, [await enrich(search, "1", ports) for _ in range(times)]

    ports, outcomes = asyncio.run(go())
    return ports, outcomes, asked, cache


# The order and the stop


def test_the_first_finder_with_an_accepted_address_ends_the_chain_and_is_its_source(tmp_path):
    first, second = named("icypeas", [FOUND]), named("hunter", [OTHER])
    ports, [outcome], _, _ = run(tmp_path, [first, second], pool=(pool := Pool()))

    assert first.asked == [DOMAIN] and second.asked == []
    assert emails_of(ports) == [(FOUND, "icypeas", "ok")] and outcome.found_emails == [FOUND]
    assert pool.claims == [("found_email", 1)]


def test_a_finder_that_knows_nothing_hands_over_to_the_next_and_its_miss_is_cached(tmp_path):
    first, second = named("icypeas"), named("hunter", [FOUND])
    ports, [outcome], _, cache = run(tmp_path, [first, second], pool=(pool := Pool()))

    assert first.asked == second.asked == [DOMAIN]
    assert emails_of(ports) == [(FOUND, "hunter", "ok")] and outcome.finder_tried
    assert cache.rows[(DOMAIN, "icypeas")].emails == [] and cache.rows[(DOMAIN, "hunter")].emails == [FOUND]
    # One find is charged however many providers were asked.
    assert pool.claims == [("found_email", 1)]


def test_a_finder_that_fails_hands_over_to_the_next_and_is_not_cached(tmp_path):
    first, second = named("icypeas", TimeoutError("slow")), named("hunter", [FOUND])
    ports, _, _, cache = run(tmp_path, [first, second])
    assert emails_of(ports) == [(FOUND, "hunter", "ok")] and (DOMAIN, "icypeas") not in cache.rows


def test_an_address_the_verifier_refuses_is_not_accepted_so_the_next_finder_is_asked(tmp_path):
    first, second = named("icypeas", [OTHER]), named("hunter", [FOUND])
    ports, [outcome], verifier, _ = run(tmp_path, [first, second], statuses={OTHER: "invalid", FOUND: "ok"})
    assert verifier.asked == [OTHER, FOUND] and emails_of(ports) == [(FOUND, "hunter", "ok")]
    assert outcome.found_emails == [FOUND]


def test_only_verified_keeps_asking_past_a_catch_all_until_an_address_is_verified(tmp_path):
    first, second, third = named("icypeas", [OTHER]), named("hunter", [FOUND]), named("third", ["hello@smile.com.au"])
    statuses = {OTHER: "catch_all", FOUND: "ok"}
    ports, [outcome], _, _ = run(tmp_path, [first, second, third], VERIFIED_ONLY, statuses=statuses)

    assert second.asked == [DOMAIN] and third.asked == []
    assert emails_of(ports, VERIFIED_ONLY) == [(OTHER, "icypeas", "catch_all"), (FOUND, "hunter", "ok")]
    # The default search stops at the catch-all: its domain takes mail, which is all it asks.
    first, second = named("icypeas", [OTHER]), named("hunter", [FOUND])
    run(tmp_path, [first, second], statuses=statuses)
    assert second.asked == []


def test_when_the_pool_pays_for_one_address_only_the_verified_one_is_kept(tmp_path):
    first, second = named("icypeas", [OTHER]), named("hunter", [FOUND])
    pool = Pool(credits=1)
    ports, [outcome], _, _ = run(
        tmp_path, [first, second], VERIFIED_ONLY, statuses={OTHER: "catch_all", FOUND: "ok"}, pool=pool
    )
    assert outcome.found_emails == [FOUND] and pool.claims == [("found_email", 1), ("found_email", 1)]


def test_two_finders_that_know_the_same_address_attach_it_once(tmp_path):
    first, second = named("icypeas", [OTHER]), named("hunter", [OTHER, FOUND])
    ports, [outcome], _, _ = run(tmp_path, [first, second], VERIFIED_ONLY, statuses={OTHER: "catch_all", FOUND: "ok"})
    assert outcome.found_emails == [OTHER, FOUND]


def test_a_repeat_of_the_task_asks_no_finder_of_the_chain_again(tmp_path):
    first, second = named("icypeas"), named("hunter", [FOUND])
    _, [_, again], _, _ = run(tmp_path, [first, second], times=2)
    assert first.asked == second.asked == [DOMAIN] and not again.finder_tried


PERSON = "olive@smile.com.au"


def personal(name, known):
    finder = named(name, known)
    finder.personal = True
    return finder


def test_a_finder_of_named_people_is_skipped_unless_the_search_keeps_personal_addresses(tmp_path):
    people = personal("findymail", [PERSON])
    ports, [outcome], _, _ = run(tmp_path, [people], pool=(pool := Pool()), statuses={PERSON: "ok"})
    assert people.asked == [] and not outcome.finder_tried and pool.claims == []

    keeps = FINDING.model_copy(update={"include_personal": True})
    people = personal("findymail", [PERSON])
    ports, [outcome], _, cache = run(tmp_path / "keeps", [people], keeps, statuses={PERSON: "ok"})
    assert people.asked == [DOMAIN] and outcome.found_emails == [PERSON]
    assert cache.rows == {}  # a named person's address never enters the shared cache


def test_a_role_finder_still_runs_before_a_skipped_personal_one(tmp_path):
    people, role = personal("findymail", [PERSON]), named("anymailfinder", [FOUND])
    ports, [outcome], _, _ = run(tmp_path, [people, role])
    assert people.asked == [] and role.asked == [DOMAIN] and outcome.found_emails == [FOUND]


def test_a_lone_finder_is_a_chain_of_one_and_no_finder_is_an_empty_chain():
    lone = DomainFinder(named("icypeas"), MemoryFinds(), ctx=None)
    assert links(lone) == (lone,) and links(None) == () and links((lone,)) == (lone,)
    assert names((lone, PatternGuess())) == {"icypeas", PATTERN_GUESS} and not lone.guessed


def test_finders_are_ordered_by_declared_price_and_the_real_ones_put_icypeas_first():
    def priced(name, usd):
        return SimpleNamespace(name=name, spec=SimpleNamespace(cost=SimpleNamespace(usd_per_1000=usd)))

    dear, cheap, unknown = priced("b", Decimal("20")), priced("c", Decimal("5")), priced("a", None)
    assert [finder.name for finder in cheapest_first([unknown, dear, cheap, named("z")])] == ["c", "b", "a", "z"]
    assert [finder.name for finder in cheapest_first([HunterFinder("k"), IcypeasFinder("k")])] == ["icypeas", "hunter"]


# The pattern guess


def test_a_guess_is_attached_only_when_the_verifier_says_the_mailbox_is_there(tmp_path):
    guesses = [f"{local}@{DOMAIN}" for local in GUESSED_LOCALS]
    assert all(email_kind(guess) == "generic" for guess in guesses)
    statuses = {guesses[0]: "catch_all", guesses[1]: "ok", guesses[2]: "ok", guesses[3]: "invalid"}
    ports, [outcome], verifier, cache = run(tmp_path, [named("icypeas"), PatternGuess(today=lambda: TODAY)], statuses=statuses)

    assert verifier.asked == guesses
    # One proven guess is enough, and a domain that accepts everything proves nothing.
    assert emails_of(ports) == [(guesses[1], PATTERN_GUESS, "ok")] and outcome.found_emails == [guesses[1]]
    assert (DOMAIN, PATTERN_GUESS) not in cache.rows


def test_a_guess_is_never_made_while_a_provider_knows_an_accepted_address(tmp_path):
    ports, _, verifier, _ = run(tmp_path, [named("icypeas", [FOUND]), PatternGuess()])
    assert verifier.asked == [FOUND] and emails_of(ports) == [(FOUND, "icypeas", "ok")]


def test_a_domain_that_accepts_every_address_gets_no_guess(tmp_path):
    statuses = {f"{local}@{DOMAIN}": "catch_all" for local in GUESSED_LOCALS}
    ports, [outcome], _, _ = run(tmp_path, [PatternGuess()], statuses=statuses)
    assert emails_of(ports) == [] and outcome.found_emails == [] and outcome.finder_tried


def test_without_a_verifier_the_guess_does_nothing(tmp_path):
    ports, [outcome], verifier, _ = run(tmp_path, [PatternGuess()], verifier=False)
    assert emails_of(ports) == [] and not outcome.finder_tried and verifier.asked == []


# Which finders a deployment has


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("PROSPEKTOR_SOURCES_DISABLED", raising=False)  # the provider keys: conftest
    return monkeypatch.setenv


def chain_names():
    built = finders.build_finders()
    return None if built is None else [finder.name for finder in built]


def test_with_no_key_there_is_no_chain_and_auto_takes_every_keyed_finder_cheapest_first(env):
    assert chain_names() is None
    env("PROSPEKTOR_HUNTER_API_KEY", "h")
    assert chain_names() == ["hunter"]
    env("PROSPEKTOR_ICYPEAS_API_KEY", "i")
    env("ANYMAILFINDER_API_KEY", "a")  # the unprefixed name is accepted as a fallback
    env("PROSPEKTOR_FINDYMAIL_API_KEY", "f")
    # By declared price: anymailfinder $8, icypeas $19, findymail $19.80, hunter $24.50 per 1,000.
    assert chain_names() == ["anymailfinder", "icypeas", "findymail", "hunter"]
    env("PROSPEKTOR_EMAIL_FINDERS", "auto")
    assert chain_names() == ["anymailfinder", "icypeas", "findymail", "hunter"]


def test_prospeo_is_on_the_platform_kill_switch_by_default_but_not_in_local_mode(env):
    env("PROSPEKTOR_PROSPEO_API_KEY", "p")
    assert chain_names() is None
    local = finders.build_finders(platform=False)
    assert [finder.name for finder in local] == ["prospeo"] and local[0].personal


def test_an_explicit_list_picks_the_finders_and_their_order_and_the_guess_goes_last(env):
    env("PROSPEKTOR_ICYPEAS_API_KEY", "i")
    env("HUNTER_API_KEY", "h")
    env("PROSPEKTOR_ANYMAILFINDER_API_KEY", "a")
    env("PROSPEKTOR_EMAIL_FINDERS", " pattern_guess, Hunter ,icypeas")
    assert chain_names() == ["hunter", "icypeas", "pattern_guess"]
    env("PROSPEKTOR_EMAIL_FINDERS", "hunter,nonesuch")
    assert chain_names() == ["hunter"]  # the list replaces auto; an unknown name is skipped
    env("PROSPEKTOR_EMAIL_FINDERS", "")
    assert chain_names() == ["anymailfinder", "icypeas", "hunter"]


def test_a_named_provider_without_its_key_is_not_in_the_chain_and_the_kill_switch_takes_one_out(env):
    env("PROSPEKTOR_EMAIL_FINDERS", "icypeas,hunter")
    assert chain_names() is None
    env("PROSPEKTOR_ICYPEAS_API_KEY", "i")
    env("PROSPEKTOR_HUNTER_API_KEY", "h")
    env("PROSPEKTOR_SOURCES_DISABLED", "foursquare_api,prospeo,icypeas")
    assert chain_names() == ["hunter"]


# Each provider's own gate and circuit


class Refusing(FakeFinder):
    async def find(self, domain, ctx):
        self.asked.append(domain)
        raise SourceRejected("refused the key (401)")


def test_a_refused_key_switches_that_finder_off_and_the_next_call_never_reaches_it():
    keys, finder = MemoryCoordination(), Refusing()
    gate = ProviderGate("icypeas", MemoryRateLimiter(), per_second=10, concurrency=2)
    gated = providers.GatedFinder(finder, gate, Circuit(keys))
    domain_finder = DomainFinder(gated, cache := MemoryFinds(), ctx=None)

    async def go():
        first = await domain_finder.find(DOMAIN)
        second = await DomainFinder(gated, cache, ctx=None).find("other.com.au")
        return first, second, await keys.get(circuit_key("icypeas"))

    first, second, flag = asyncio.run(go())
    assert first is None and second is None and finder.asked == [DOMAIN]
    assert flag == "refused the key (401)" and cache.rows == {}


def test_a_finder_s_gate_takes_the_limits_its_own_declaration_gives():
    runtime = SimpleNamespace(gates={}, limiter=MemoryRateLimiter())
    icypeas, plain = IcypeasFinder("k"), named("other")
    gate = providers.finder_gate(runtime, icypeas)
    assert gate is providers.finder_gate(runtime, icypeas) and gate.source == "icypeas"
    assert gate._bucket.rate.per_second == icypeas.spec.rate_limit.requests_per_second
    assert providers.finder_gate(runtime, plain)._bucket.rate.per_second == providers.get_enrich_settings().find_rate_per_s
    assert sorted(runtime.gates) == ["icypeas", "other"]


def test_the_worker_runs_a_chain_past_a_refused_provider_and_records_the_one_that_answered(tmp_path):
    verifier, refused, second = NamedVerifier({FOUND: "ok"}), Refusing(), named("hunter", [FOUND])
    ctx = context(
        tmp_path, FINDING, crawled(), stage="enrich",
        verifier=lambda: verifier, finder=lambda: (refused, second, PatternGuess()),
    )  # fmt: skip
    done = asyncio.run(worker._enrich(ctx))

    assert refused.asked == [DOMAIN] and second.asked == [DOMAIN] and verifier.asked == [FOUND]
    assert [(e.value, e.source, e.verification) for e in ctx.lead().emails] == [(FOUND, "hunter", "ok")]
    assert done.result["found_emails"] == [FOUND] and "unavailable" not in done.result
    assert sorted(ctx.runtime.gates) == ["hunter", "icypeas", "millionverifier"]
    assert asyncio.run(ctx.runtime.keys.get(circuit_key("icypeas"))) and ctx.claims == [("found_email", 1)]


def test_the_worker_s_chain_with_no_verifier_changes_nothing(tmp_path):
    finder = named("icypeas", [FOUND])
    ctx = context(tmp_path, FINDING, crawled(), stage="enrich", finder=lambda: (finder, PatternGuess()))
    done = asyncio.run(worker._enrich(ctx))
    assert finder.asked == [] and done.result["found_emails"] == [] and ctx.claims == []
