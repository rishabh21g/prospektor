import csv
import time

import duckdb
import pytest

from prospektor.core.export import write_csv
from prospektor.core.models import Found, SiteResult
from prospektor.core.pipeline import find_leads
from prospektor.core.suppression import Suppression
from prospektor.discovery import overture

DENTAL = ["health_care", "outpatient_care_facility", "dental_clinic"]
PLACES = [
    # id, name, confidence, websites, emails, phones, status, basic_category, category, hierarchy, lng, lat
    ("1", "Smile Dental", 0.95, ["http://smile.com.au"], None, ["(02) 5550 9094"], None, "dental_clinic", "dental_clinic", DENTAL, 151.2093, -33.8688),
    ("2", "Smile Dental", 0.80, ["smile.com.au"], ["Info@Smile.com.au"], None, "open", "dental_clinic", "general_dentistry", DENTAL + ["general_dentistry"], 151.2094, -33.8689),
    ("3", "Low Confidence Dental", 0.30, None, None, None, None, "dental_clinic", "dental_clinic", DENTAL, 151.21, -33.87),
    ("4", "Closed Dental", 0.90, None, None, None, "permanently_closed", "dental_clinic", "dental_clinic", DENTAL, 151.21, -33.87),
    ("5", "Far Away Dental", 0.90, None, None, None, None, "dental_clinic", "dental_clinic", DENTAL, 151.50, -33.87),
    ("6", "Corner Cafe", 0.90, None, None, None, None, "cafe", "cafe", ["food_and_drink", "casual_eatery", "cafe"], 151.21, -33.87),
    ("7", "Harbour Dental", 0.85, ["https://facebook.com/harbourdental"], None, ["+61290000003"], None, "dental_clinic", "dental_clinic", DENTAL, 151.22, -33.86),
    ("8", "Bay Dental", 0.70, ["https://www.baydental.com.au"], ["jane.smith@baydental.com.au", "reception@baydental.com.au"], None, None, "dental_clinic", "dental_clinic", DENTAL, 151.23, -33.86),
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A prospektor home whose Overture region cache is a small local fixture."""
    path = tmp_path / "places.parquet"
    con = duckdb.connect()
    con.execute(
        """CREATE TABLE places (id VARCHAR, name VARCHAR, confidence DOUBLE, websites VARCHAR[], emails VARCHAR[],
           phones VARCHAR[], operating_status VARCHAR, basic_category VARCHAR, category VARCHAR,
           hierarchy VARCHAR[], lng DOUBLE, lat DOUBLE)"""
    )
    con.executemany("INSERT INTO places VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", PLACES)
    con.execute(
        f"""COPY (SELECT *, []::VARCHAR[] AS socials, '1 George St' AS address, 'Sydney' AS locality,
            '2000' AS postcode, 'NSW' AS region, 'AU' AS country FROM places) TO '{path}' (FORMAT parquet)"""
    )
    monkeypatch.setattr(overture, "current_release", lambda cache_dir: "2026-09-23.1")
    monkeypatch.setattr(overture, "fetch_region", lambda bbox, cache_dir, release: path)
    return tmp_path


def test_find_leads_filters_normalises_and_dedupes(home):
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, crawl=False, home=home)

    assert result.categories == ["dental_clinic"]
    assert result.found == 4
    assert [lead.name for lead in result.leads] == ["Smile Dental", "Harbour Dental", "Bay Dental"]

    smile, harbour, _ = result.leads
    assert smile.domain == "smile.com.au"
    assert [p.value for p in smile.phones] == ["+61255509094"]
    assert [(e.value, e.kind) for e in smile.emails] == [("info@smile.com.au", "generic")]
    assert harbour.website == "https://facebook.com/harbourdental"
    assert harbour.domain is None


def test_limit_keeps_highest_confidence(home):
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, limit=1, crawl=False, home=home)
    assert [lead.name for lead in result.leads] == ["Smile Dental"]


def test_write_csv(home, tmp_path):
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, crawl=False, home=home)
    out = tmp_path / "leads.csv"
    write_csv(result.leads, out)

    rows = list(csv.DictReader(out.open(encoding="utf-8")))
    assert len(rows) == 3
    assert rows[0]["website"] == "http://smile.com.au"
    assert rows[0]["phones"] == "+61255509094"
    assert rows[0]["emails"] == "info@smile.com.au"
    assert rows[0]["email_types"] == "generic"
    assert rows[0]["email_sources"] == "overture"


def _emails(result) -> dict[str, list[str]]:
    return {lead.name: [email.value for email in lead.emails] for lead in result.leads}


def test_personal_emails_are_opt_in(home):
    search = dict(category="dentist", region="-33.8688,151.2093", radius_km=5, crawl=False, home=home)
    messages = []
    assert _emails(find_leads(**search, on_status=messages.append))["Bay Dental"] == ["reception@baydental.com.au"]
    assert "Left out 1 personal emails (opt-in)" in messages
    assert _emails(find_leads(**search, include_personal=True))["Bay Dental"] == [
        "jane.smith@baydental.com.au",
        "reception@baydental.com.au",
    ]


def test_suppression_removes_emails_and_leads(home):
    search = dict(category="dentist", region="-33.8688,151.2093", radius_km=5, crawl=False, home=home)
    suppression = Suppression(home)
    suppression.add("reception@baydental.com.au")
    assert _emails(find_leads(**search)) == {
        "Smile Dental": ["info@smile.com.au"],
        "Harbour Dental": [],
        "Bay Dental": [],
    }

    suppression.add("smile.com.au")
    # A suppressed domain takes the whole lead, and does not use up a place under the limit.
    result = find_leads(**search, limit=2)
    assert [lead.name for lead in result.leads] == ["Harbour Dental", "Bay Dental"]
    assert result.emails_before_crawl == 0


def fake_crawl(monkeypatch, emails=(), text="", crawled=None):
    """Replace the network half of the crawl: every site publishes these emails and this text."""
    from prospektor.core import pipeline

    async def crawl_site(url, fetcher, robots, delay):
        if crawled is not None:
            crawled.append(url)
        found = [Found(value=email, page=url, method="mailto") for email in emails]
        return SiteResult(url=url, status="ok", emails=found, text=text)

    async def has_mx(domain):
        return True

    monkeypatch.setattr(pipeline, "crawl_site", crawl_site)
    monkeypatch.setattr(pipeline, "has_mx", has_mx)
    monkeypatch.setattr(pipeline, "CRAWL_DELAY", 0)


def test_suppression_applies_to_crawled_emails(home, monkeypatch):
    fake_crawl(monkeypatch, emails=["owner@gmail.com", "jane.smith@smile.com.au"])
    Suppression(home).add("owner@gmail.com")
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, limit=1, home=home)
    assert _emails(result) == {"Smile Dental": ["info@smile.com.au"]}


def test_scoring_needs_the_crawl(home):
    with pytest.raises(ValueError):
        find_leads("dentist", "-33.8688,151.2093", radius_km=5, crawl=False, icp="multi-chair clinics", home=home)


def test_with_no_ai_provider_leads_get_the_rule_based_score_and_a_warning(home, monkeypatch):
    from prospektor.ai.icp import HEURISTIC_LABEL
    from prospektor.core import pipeline

    fake_crawl(monkeypatch, text="We do implants.")
    monkeypatch.setattr(pipeline, "make_client", lambda: None)
    said = []
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, icp="dental clinics", home=home, on_status=said.append)
    scored = [lead for lead in result.leads if lead.icp_score is not None]
    assert scored and all(lead.icp_reasons[0] == HEURISTIC_LABEL and lead.outreach_opener is None for lead in scored)
    assert any("No AI provider is configured" in line for line in said)


def test_scored_leads_are_ranked_and_site_text_is_not_exported(home, monkeypatch, tmp_path):
    from prospektor.ai.client import AIUsage
    from prospektor.core import pipeline
    from prospektor.core.export import write_json
    from prospektor.core.store import CrawlCache

    # A site cached before text capture: scoring needs its text, so it has to be crawled again.
    cache = CrawlCache(home / "crawl.sqlite")
    cache._db.execute(
        "INSERT INTO crawl VALUES (?, ?, ?)",
        ("http://smile.com.au", time.time(), '{"url": "http://smile.com.au", "status": "ok", "pages": 1}'),
    )
    cache._db.commit()
    cache.close()
    crawled = []
    fake_crawl(monkeypatch, text="We do implants.", crawled=crawled)

    # The stages score and draft one lead per call, so each fake counts what it was given.
    async def fake_score(leads, icp, client=None, offer=None):
        scores = {"Smile Dental": 40, "Harbour Dental": 90}
        scored = [lead.model_copy(update={"icp_score": scores.get(lead.name)}) for lead in leads]
        return scored, AIUsage(done=sum(1 for lead in scored if lead.icp_score is not None))

    async def fake_outreach(leads, icp, offer=None, tone="", threshold=60, client=None):
        drafted = [
            lead.model_copy(update={"outreach_opener": f"Hi {lead.name}"}) if (lead.icp_score or 0) >= threshold else lead
            for lead in leads
        ]
        return drafted, AIUsage(done=sum(1 for lead in drafted if lead.outreach_opener))

    monkeypatch.setattr(pipeline, "make_client", lambda: None)
    monkeypatch.setattr(pipeline, "score_leads", fake_score)
    monkeypatch.setattr(pipeline, "suggest_outreach", fake_outreach)

    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, icp="implant clinics", home=home)
    assert "http://smile.com.au" in crawled
    assert [(lead.name, lead.icp_score) for lead in result.leads[:2]] == [("Harbour Dental", 90), ("Smile Dental", 40)]
    assert result.leads[0].outreach_opener == "Hi Harbour Dental" and result.leads[1].outreach_opener is None
    assert (result.scored, result.openers) == (2, 1)

    out = tmp_path / "leads.json"
    write_json(result.leads, out)
    assert "site_text" not in out.read_text() and "We do implants" not in out.read_text()


def test_overture_values_carry_the_release_date(home):
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, crawl=False, home=home)
    smile = result.leads[0]
    assert smile.emails[0].fetched == "2026-09-23"
    assert smile.phones[0].fetched == smile.emails[0].fetched


class FakeVerifier:
    name = "fake"

    def __init__(self, statuses):
        self.statuses, self.asked = statuses, []

    async def verify(self, email):
        self.asked.append(email)
        return self.statuses.get(email, "invalid")

    async def aclose(self):
        pass


def test_verify_records_results_and_only_verified_filters(home, monkeypatch):
    from prospektor.core import pipeline

    verifier = FakeVerifier({"info@smile.com.au": "ok", "reception@baydental.com.au": "catch_all"})
    monkeypatch.setattr(pipeline, "make_verifier", lambda: verifier)
    search = dict(category="dentist", region="-33.8688,151.2093", radius_km=5, crawl=False, home=home)
    Suppression(home).add("nobody@example.org")

    messages = []
    result = find_leads(**search, verify=True, on_status=messages.append)
    statuses = {e.value: e.verification for lead in result.leads for e in lead.emails}
    assert statuses == {"info@smile.com.au": "ok", "reception@baydental.com.au": "catch_all"}
    # The personal address was left out before verification, so it was never sent.
    assert sorted(verifier.asked) == sorted(statuses)
    assert (result.verified, result.verified_cached, result.verify_failed) == (2, 0, 0)
    assert "Verified 2 addresses, 0 more from cache" in messages
    assert (home / "verify.sqlite").exists()

    result = find_leads(**search, only_verified=True)
    assert _emails(result) == {"Smile Dental": ["info@smile.com.au"], "Harbour Dental": [], "Bay Dental": []}
    assert (result.verified, result.verified_cached) == (0, 2)
    assert len(verifier.asked) == 2


def test_verify_without_a_key_fails_before_any_work(home, monkeypatch):
    from prospektor.verify.provider import MissingVerifierKey

    monkeypatch.delenv("MILLIONVERIFIER_API_KEY", raising=False)
    monkeypatch.setattr(overture, "fetch_region", lambda *args: pytest.fail("searched before checking the key"))
    with pytest.raises(MissingVerifierKey):
        find_leads("dentist", "-33.8688,151.2093", radius_km=5, crawl=False, verify=True, home=home)


def test_sibling_branch_emails_are_dropped_after_the_crawl(home, monkeypatch):
    from prospektor.core import pipeline

    fake_crawl(monkeypatch, emails=["sydney@smile.com.au", "perth@smile.com.au"])
    monkeypatch.setattr(pipeline, "_place_postcodes", lambda places: {"sydney": {"2000"}, "perth": {"6000"}})
    result = find_leads("dentist", "-33.8688,151.2093", radius_km=5, limit=1, home=home)
    assert _emails(result) == {"Smile Dental": ["info@smile.com.au", "sydney@smile.com.au"]}


def test_place_postcodes_come_from_the_region(home):
    from prospektor.core.pipeline import _place_postcodes

    assert _place_postcodes(home / "places.parquet") == {"sydney": {"2000"}}
