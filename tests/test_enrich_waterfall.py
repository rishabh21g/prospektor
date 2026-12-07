"""The email waterfall of the `enrich` stage, with a fake finder and a fake verifier.

No finder or verifier client is built; these are the seams one plugs into.
"""

import asyncio
from datetime import date

import pytest
from test_pipeline import FakeVerifier
from test_stages import SEARCH, MemoryVerifications, dataset_lead, make_ports, stored

from prospektor.core.models import Contact
from prospektor.core.suppression import Suppression
from prospektor.pipeline.finding import DomainFinder, owned
from prospektor.pipeline.models import Tally
from prospektor.pipeline.ports import Finds
from prospektor.pipeline.stages.enrich import enrich, satisfied
from prospektor.pipeline.verification import EmailChecker
from prospektor.sources.record import ContactValue
from prospektor.verify.provider import VerifierRejected

FOUND = "hello@smile.com.au"
FINDING = SEARCH.model_copy(update={"find_emails": True})
TODAY = date(2026, 10, 8)


class FakeFinder:
    """Stands in for a `find_email` connector: the addresses it knows per domain, or an error to raise."""

    name = "icypeas"

    def __init__(self, known=None):
        self.known = {"smile.com.au": [FOUND]} if known is None else known
        self.asked: list[str] = []

    async def find(self, domain, ctx):
        self.asked.append(domain)
        answer = self.known.get(domain, [])
        if isinstance(answer, Exception):
            raise answer
        return [ContactValue(value=value, source=self.name, fetched_at=TODAY) for value in answer]


class MemoryFinds:
    def __init__(self):
        self.rows: dict[tuple[str, str], Finds] = {}

    async def get(self, domain, provider):
        return self.rows.get((domain, provider))

    async def put(self, domain, provider, finds):
        self.rows[(domain, provider)] = finds


class Pool:
    """The budget gate over a pool of credits, one credit per unit."""

    def __init__(self, credits=100):
        self.left, self.claims = credits, []

    async def claim(self, metric, units):
        self.claims.append((metric, units))
        if units > self.left:
            return False
        self.left -= units
        return True


def crawled(lead_id="1", **fields):
    """A lead whose site was crawled and published no address."""
    return dataset_lead(lead_id, **dict(emails=[], crawl_status="ok") | fields)


def run(tmp_path, lead, search=FINDING, *, finder=None, statuses=None, pool=None, cache=None, times=1, **overrides):
    """One lead through enrich. Returns the ports, the outcomes, the finder and the verifier.

    `overrides` replace ports: `emails=None` is a task with no verifier, `finder_port=None` one with no finder.
    """
    finder = FakeFinder() if finder is None else finder
    verifier = FakeVerifier({FOUND: "ok"} if statuses is None else statuses)
    cache = MemoryFinds() if cache is None else cache

    async def go():
        fields = dict(
            emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
            finder=DomainFinder(finder, cache, ctx=None, today=lambda: TODAY),
            claim=pool.claim if pool else None,
        )
        if "finder_port" in overrides:
            fields["finder"] = overrides.pop("finder_port")
        ports = make_ports(tmp_path, **fields | overrides)
        await ports.leads.add(search.id, [lead])
        return ports, [await enrich(search, lead.id, ports) for _ in range(times)]

    ports, outcomes = asyncio.run(go())
    return ports, outcomes, finder, verifier


def emails_of(ports, search=FINDING):
    return [(e.value, e.source, e.verification) for e in stored(ports, "1", search).emails]


def test_a_crawled_lead_with_no_address_gets_the_found_one_verified_and_is_charged_for_the_find(tmp_path):
    pool = Pool()
    ports, [outcome], finder, verifier = run(tmp_path, crawled(), pool=pool)

    assert finder.asked == ["smile.com.au"] and verifier.asked == [FOUND]
    assert emails_of(ports) == [(FOUND, "icypeas", "ok")]
    found = stored(ports, "1", FINDING).emails[0]
    assert (found.kind, found.mx, found.fetched) == ("generic", True, "2026-10-08")
    # The find is charged; the check that guards it is not.
    assert (outcome.found_emails, outcome.billable_emails, outcome.finder_tried) == ([FOUND], [], True)
    assert pool.claims == [("found_email", 1)]


async def no_mx(domain):
    return False


async def mx_unanswered(domain):
    return None


@pytest.mark.parametrize(
    ("why", "lead", "search", "ports_fields"),
    [
        ("not asked for", crawled(), SEARCH, {}),
        ("it has a usable address", dataset_lead(crawl_status="ok"), FINDING, {}),
        ("its site is on a shared host", crawled(domain=None), FINDING, {}),
        ("its site was never crawled", crawled(crawl_status=None), FINDING, {}),
        ("its crawl ended in an error", crawled(crawl_status="error"), FINDING, {}),
        ("its domain takes no mail", crawled(), FINDING, {"check_mx": no_mx}),
        ("DNS gave no answer", crawled(), FINDING, {"check_mx": mx_unanswered}),
        ("no verifier to check what is found", crawled(), FINDING, {"emails": None}),
    ],
)
def test_the_finder_is_not_asked_when(tmp_path, why, lead, search, ports_fields):
    pool = Pool()
    ports, [outcome], finder, _ = run(tmp_path, lead, search, pool=pool, **ports_fields)
    assert finder.asked == [] and not outcome.finder_tried, why
    assert ("found_email", 1) not in pool.claims and outcome.found_emails == []


@pytest.mark.parametrize("status", ["blocked", "robots"])
def test_a_site_the_crawl_could_not_read_is_where_the_finder_looks(tmp_path, status):
    ports, [outcome], finder, _ = run(tmp_path, crawled(crawl_status=status))
    assert finder.asked == ["smile.com.au"] and outcome.found_emails == [FOUND]


def test_a_suppressed_site_is_never_sent_to_the_finder(tmp_path):
    suppression = Suppression(tmp_path / "suppression")
    suppression.add("smile.com.au")
    ports, [outcome], finder, verifier = run(tmp_path, crawled(), suppression=suppression)
    assert finder.asked == [] and verifier.asked == [] and emails_of(ports) == []


def test_a_suppressed_or_personal_found_address_is_neither_verified_nor_attached(tmp_path):
    suppression = Suppression(tmp_path / "suppression")
    suppression.add("blocked@smile.com.au")
    finder = FakeFinder({"smile.com.au": ["blocked@smile.com.au", "jane.smith@smile.com.au", FOUND]})
    statuses = {"blocked@smile.com.au": "ok", "jane.smith@smile.com.au": "ok", FOUND: "ok"}
    ports, [outcome], _, verifier = run(tmp_path, crawled(), finder=finder, statuses=statuses, suppression=suppression)
    assert verifier.asked == [FOUND] and outcome.found_emails == [FOUND]

    personal = FINDING.model_copy(update={"include_personal": True})
    ports, [outcome], _, verifier = run(
        tmp_path, crawled(), personal, finder=finder, statuses=statuses, suppression=suppression
    )
    assert sorted(verifier.asked) == [FOUND, "jane.smith@smile.com.au"]
    assert sorted(outcome.found_emails) == [FOUND, "jane.smith@smile.com.au"]


@pytest.mark.parametrize(
    ("status", "attached"),
    [("ok", True), ("catch_all", True), ("invalid", False), ("disposable", False), ("unknown", False)],
)
def test_a_found_address_is_attached_only_with_an_answer_that_does_not_refuse_it(tmp_path, status, attached):
    ports, [outcome], _, _ = run(tmp_path, crawled(), statuses={FOUND: status})
    assert emails_of(ports) == ([(FOUND, "icypeas", status)] if attached else [])
    assert outcome.found_emails == ([FOUND] if attached else []) and outcome.finder_tried


def test_a_found_address_on_another_domain_or_a_public_mail_host_is_discarded(tmp_path):
    finder = FakeFinder({"smile.com.au": ["smile.dental@gmail.com", "info@agency.com", "not an address", FOUND, FOUND]})
    ports, [outcome], _, verifier = run(tmp_path, crawled(), finder=finder)
    assert verifier.asked == [FOUND] and outcome.found_emails == [FOUND]
    assert owned(["Info@Smile.com.au ", "x@mail.smile.com.au", "a@other.com"], "smile.com.au") == [
        "info@smile.com.au", "x@mail.smile.com.au",
    ]  # fmt: skip


def test_a_finder_that_gives_no_answer_skips_the_step_and_is_asked_again_next_time(tmp_path):
    cache = MemoryFinds()
    finder = FakeFinder({"smile.com.au": TimeoutError("slow")})
    ports, [outcome], _, verifier = run(tmp_path, crawled(), finder=finder, cache=cache)
    assert (outcome.found_emails, verifier.asked, cache.rows) == ([], [], {})

    finder.known = {"smile.com.au": [FOUND]}
    _, [outcome], _, _ = run(tmp_path, crawled(), finder=finder, cache=cache)
    assert outcome.found_emails == [FOUND] and finder.asked == ["smile.com.au"] * 2


def test_a_cached_find_makes_no_provider_call_and_goes_through_the_rules_and_the_verifier_again(tmp_path):
    cache = MemoryFinds()
    _, _, finder, _ = run(tmp_path, crawled(), cache=cache)
    assert cache.rows == {("smile.com.au", "icypeas"): Finds(emails=[FOUND], checked=TODAY)}

    suppression = Suppression(tmp_path / "suppression")
    suppression.add(FOUND)
    ports, [outcome], _, verifier = run(tmp_path, crawled(), finder=finder, cache=cache, suppression=suppression)
    assert finder.asked == ["smile.com.au"] and verifier.asked == [] and outcome.found_emails == []

    pool = Pool()
    ports, [outcome], _, verifier = run(tmp_path, crawled(), finder=finder, cache=cache, pool=pool)
    # A cached find is charged like a fresh one, and keeps the day the provider was asked.
    assert finder.asked == ["smile.com.au"] and outcome.found_emails == [FOUND] and pool.claims == [("found_email", 1)]
    assert stored(ports, "1", FINDING).emails[0].fetched == "2026-10-08"


def test_a_domain_with_no_known_address_is_cached_too(tmp_path):
    cache = MemoryFinds()
    finder = FakeFinder({})
    for _ in range(2):
        _, [outcome], _, _ = run(tmp_path, crawled(), finder=finder, cache=cache)
    assert finder.asked == ["smile.com.au"] and outcome.found_emails == [] and outcome.finder_tried


def test_the_finder_is_skipped_and_counted_when_the_credit_pool_is_used_up(tmp_path):
    pool = Pool(credits=0)
    ports, [outcome], finder, verifier = run(tmp_path, crawled(), pool=pool)
    assert finder.asked == [] and verifier.asked == []
    assert (outcome.find_skipped_budget, outcome.finder_tried, outcome.found_emails) == (1, False, [])


def test_found_addresses_beyond_the_first_are_kept_only_if_the_pool_pays_for_them(tmp_path):
    second = "bookings@smile.com.au"
    finder = FakeFinder({"smile.com.au": [FOUND, second]})
    statuses = {FOUND: "ok", second: "catch_all"}

    pool = Pool(credits=1)
    _, [outcome], _, _ = run(tmp_path, crawled(), finder=finder, statuses=statuses, pool=pool)
    assert outcome.found_emails == [FOUND] and pool.claims == [("found_email", 1), ("found_email", 1)]

    pool = Pool(credits=2)
    _, [outcome], _, _ = run(tmp_path, crawled(), finder=finder, statuses=statuses, pool=pool)
    assert outcome.found_emails == [FOUND, second] and pool.left == 0


def test_a_repeated_enrich_neither_asks_the_finder_again_nor_attaches_twice(tmp_path):
    pool = Pool()
    ports, outcomes, finder, verifier = run(tmp_path, crawled(), pool=pool, times=2)
    assert finder.asked == ["smile.com.au"] and verifier.asked == [FOUND]
    assert emails_of(ports) == [(FOUND, "icypeas", "ok")]
    # The second run finds the lead satisfied: nothing is claimed or charged again.
    assert [outcome.found_emails for outcome in outcomes] == [[FOUND], []] and pool.claims == [("found_email", 1)]


def test_only_verified_asks_the_finder_once_when_the_verifier_accepted_none_of_the_lead_s_addresses(tmp_path):
    search = FINDING.model_copy(update={"only_verified": True})
    lead = dataset_lead(crawl_status="ok")
    pool = Pool()
    ports, outcomes, finder, verifier = run(
        tmp_path, lead, search, statuses={"info@smile.com.au": "invalid", FOUND: "ok"}, pool=pool, times=2
    )
    assert emails_of(ports, search) == [("info@smile.com.au", "overture", "invalid"), (FOUND, "icypeas", "ok")]
    assert finder.asked == ["smile.com.au"] and sorted(verifier.asked) == [FOUND, "info@smile.com.au"]
    first = outcomes[0]
    # The search's own address is a verified email; the found one is charged as a find only.
    assert (first.billable_emails, first.found_emails) == (["info@smile.com.au"], [FOUND])
    assert pool.claims[:2] == [("verified_email", 1), ("found_email", 1)]

    accepted = dataset_lead(crawl_status="ok")
    _, [outcome], finder, _ = run(tmp_path, accepted, search, statuses={"info@smile.com.au": "ok"})
    assert finder.asked == [] and not outcome.finder_tried


def test_a_found_address_the_finder_never_fixes_is_tried_once_per_lead(tmp_path):
    """only_verified, and the found address is refused too: there is no second loop."""
    search = FINDING.model_copy(update={"only_verified": True})
    ports, outcomes, finder, _ = run(tmp_path, crawled(), search, statuses={FOUND: "invalid"}, times=2)
    # The second run reads the cached find; the provider is asked once.
    assert finder.asked == ["smile.com.au"] and emails_of(ports, search) == []


def test_verification_beyond_the_credit_pool_is_skipped_counted_and_not_charged(tmp_path):
    search = SEARCH.model_copy(update={"verify": True})
    lead = dataset_lead(emails=[Contact(value="info@smile.com.au"), Contact(value="north@smile.com.au")])
    pool = Pool(credits=1)
    ports, [outcome], _, verifier = run(tmp_path, lead, search, pool=pool)
    assert verifier.asked == [] and pool.claims == [("verified_email", 2)]
    assert (outcome.verify_skipped_budget, outcome.billable_emails, outcome.verification) == (2, [], {})
    # The MX check costs nothing and still ran.
    assert [(e.mx, e.verification) for e in stored(ports, "1", search).emails] == [(True, None), (True, None)]


def test_an_address_with_no_answer_is_not_billable_and_a_cached_answer_is(tmp_path):
    search = SEARCH.model_copy(update={"verify": True})
    lead = dataset_lead(emails=[Contact(value="info@smile.com.au"), Contact(value="north@smile.com.au")])
    statuses = {"info@smile.com.au": "ok", "north@smile.com.au": "unknown"}
    _, outcomes, _, _ = run(tmp_path, lead, search, statuses=statuses, times=2)
    assert [outcome.billable_emails for outcome in outcomes] == [["info@smile.com.au"]] * 2

    class Refusing(FakeVerifier):
        async def verify(self, email):
            raise VerifierRejected("insufficient credits")

    async def refused():
        ports = make_ports(tmp_path, emails=EmailChecker(Refusing({}), MemoryVerifications(), retry_delay=0))
        await ports.leads.add(search.id, [lead])
        return await enrich(search, "1", ports), ports.emails.rejected

    outcome, rejected = asyncio.run(refused())
    assert outcome.billable_emails == [] and rejected == ["insufficient credits"]


def test_with_no_finder_registered_the_step_is_left_out_and_the_rest_is_unchanged(tmp_path):
    search = FINDING.model_copy(update={"verify": True})
    pool = Pool()
    ports, [outcome], _, verifier = run(tmp_path, dataset_lead(crawl_status="ok"), search, pool=pool, finder_port=None)
    assert verifier.asked == ["info@smile.com.au"] and pool.claims == [("verified_email", 1)]
    assert not outcome.finder_tried and outcome.billable_emails == ["info@smile.com.au"]

    _, [outcome], _, _ = run(tmp_path, crawled(), finder_port=None)
    assert outcome.model_dump() == {
        "verification": {}, "billable_emails": [], "verify_skipped_budget": 0,
        "found_emails": [], "finder_tried": False, "find_skipped_budget": 0,
        "source_values": {}, "source_stopped": {}, "source_failed": [],
    }  # fmt: skip


def test_the_stop_condition_for_emails():
    refused, unanswered = Contact(value="a@x.com", mx=False), Contact(value="b@x.com")
    accepted = Contact(value="c@x.com", mx=True, verification="ok")
    only = SEARCH.model_copy(update={"only_verified": True})
    assert not satisfied(SEARCH, []) and not satisfied(SEARCH, [refused])
    assert satisfied(SEARCH, [refused, unanswered])
    assert not satisfied(only, [unanswered]) and satisfied(only, [unanswered, accepted])


def test_found_addresses_count_among_the_lookups_of_the_search(tmp_path):
    _, [outcome], _, _ = run(tmp_path, crawled())
    tally = Tally()
    tally.enriched(outcome)
    assert tally.verified("verifier") == 1


def test_a_lead_given_its_first_address_by_the_finder_gets_its_mail_profile(tmp_path):
    from prospektor.core.models import MailProfile

    asked = []

    async def profile(domain):
        asked.append(domain)
        return MailProfile(provider="google")

    ports, _, _, _ = run(tmp_path, crawled(), mail_profile=profile)
    assert asked == ["smile.com.au"] and stored(ports, "1", FINDING).mail == MailProfile(provider="google")
