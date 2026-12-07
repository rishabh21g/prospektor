import csv
import json

from prospektor.core.export import CSV_COLUMNS, write_csv, write_json
from prospektor.core.models import Contact, Lead

LEAD = Lead(
    id="1",
    name="Café Dental",
    lat=-33.8688,
    lng=151.2093,
    website="https://smile.com.au",
    domain="smile.com.au",
    phones=[Contact(value="+61255509094", confirmed=True, fetched="2026-10-01")],
    emails=[
        Contact(value="info@smile.com.au", kind="generic", mx=True, fetched="2026-09-23"),
        Contact(value="jane.smith@smile.com.au", source="crawl", page="https://smile.com.au/team", kind="personal",
                fetched="2026-10-01"),
    ],  # fmt: skip
    confidence=0.9,
    crawl_status="ok",
)


def test_write_json_keeps_full_contacts(tmp_path):
    out = tmp_path / "leads.json"
    write_json([LEAD], out)

    assert "Café" in out.read_text(encoding="utf-8")
    (lead,) = json.loads(out.read_text(encoding="utf-8"))
    assert lead["name"] == "Café Dental"
    assert lead["phones"][0]["confirmed"] is True
    crawled = lead["emails"][1]
    assert crawled["value"] == "jane.smith@smile.com.au"
    assert crawled["source"] == "crawl"
    assert crawled["page"] == "https://smile.com.au/team"
    assert crawled["kind"] == "personal"
    assert crawled["mx"] is None
    assert lead["emails"][0]["mx"] is True
    assert (lead["emails"][0]["fetched"], crawled["fetched"]) == ("2026-09-23", "2026-10-01")
    assert crawled["verification"] is None
    assert [Lead.model_validate(lead)] == [LEAD]


def test_write_csv_joins_contacts_and_sources(tmp_path):
    out = tmp_path / "leads.csv"
    write_csv([LEAD], out)

    (row,) = csv.DictReader(out.open(encoding="utf-8"))
    assert list(row) == CSV_COLUMNS
    assert row["emails"] == "info@smile.com.au; jane.smith@smile.com.au"
    assert row["email_types"] == "generic; personal"
    assert row["email_mx"] == "yes; unknown"
    assert row["email_sources"] == "overture; https://smile.com.au/team"
    assert row["phone_sources"] == "overture+site"
    assert row["email_fetched"] == "2026-09-23; 2026-10-01"
    assert row["phone_fetched"] == "2026-10-01"
    assert row["email_verified"] == ""


def test_write_csv_lists_the_verifier_result_per_email(tmp_path):
    emails = [email.model_copy(update={"verification": status}) for email, status in zip(LEAD.emails, ("ok", "catch_all"))]
    out = tmp_path / "leads.csv"
    write_csv([LEAD.model_copy(update={"emails": emails})], out)
    (row,) = csv.DictReader(out.open(encoding="utf-8"))
    assert row["email_verified"] == "ok; catch_all"
