import csv
import json

import pytest
from test_pipeline import home  # noqa: F401  (fixture: a home with a local Overture cache)
from typer.testing import CliRunner

from prospektor import cli
from prospektor.core.suppression import FILE_NAME

runner = CliRunner()
SEARCH = ["search", "dentist", "--region", "-33.8688,151.2093", "--radius", "5km", "--no-crawl"]


@pytest.fixture
def env(home, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROSPEKTOR_HOME", str(home))
    monkeypatch.chdir(home)
    return home


def test_version():
    result = runner.invoke(cli.app, ["--version"])
    assert result.exit_code == 0
    assert result.output.startswith("prospektor ")


def test_search_writes_csv_by_default(env):
    result = runner.invoke(cli.app, SEARCH)
    assert result.exit_code == 0, result.output
    assert "Wrote leads.csv" in result.output
    rows = list(csv.DictReader((env / "leads.csv").open(encoding="utf-8")))
    assert [row["name"] for row in rows] == ["Smile Dental", "Harbour Dental", "Bay Dental"]


def test_search_writes_json_from_extension_or_format(env):
    result = runner.invoke(cli.app, [*SEARCH, "--out", str(env / "out.json")])
    assert result.exit_code == 0, result.output
    leads = json.loads((env / "out.json").read_text(encoding="utf-8"))
    assert leads[0]["emails"][0]["value"] == "info@smile.com.au"
    assert leads[0]["emails"][0]["source"] == "overture"

    result = runner.invoke(cli.app, [*SEARCH, "--format", "json"])
    assert result.exit_code == 0, result.output
    assert "Wrote leads.json" in result.output
    assert len(json.loads((env / "leads.json").read_text(encoding="utf-8"))) == 3


def test_notice_is_shown_once(env):
    first = runner.invoke(cli.app, SEARCH)
    second = runner.invoke(cli.app, SEARCH)
    assert "Spam Act" in first.output and "CAN-SPAM" in first.output
    assert "Spam Act" not in second.output


def test_suppress_commands_and_search(env):
    assert "Suppressed email" in runner.invoke(cli.app, ["suppress", "add", "Info@Smile.com.au"]).output
    assert "already suppressed" in runner.invoke(cli.app, ["suppress", "add", "info@smile.com.au"]).output
    assert "smile" not in (env / FILE_NAME).read_text()

    listing = runner.invoke(cli.app, ["suppress", "list"]).output
    assert "1 emails and 0 domains" in listing
    assert "smile" not in listing

    result = runner.invoke(cli.app, [*SEARCH, "--out", str(env / "out.json")])
    assert "Suppression list removed 0 leads and 1 emails" in result.output
    leads = json.loads((env / "out.json").read_text(encoding="utf-8"))
    assert leads[0]["name"] == "Smile Dental" and leads[0]["emails"] == []

    assert "Removed email" in runner.invoke(cli.app, ["suppress", "remove", "info@smile.com.au"]).output
    assert "not on the list" in runner.invoke(cli.app, ["suppress", "remove", "info@smile.com.au"]).output

    bad = runner.invoke(cli.app, ["suppress", "add", "dentist"])
    assert bad.exit_code == 1


def test_ctrl_c_exits_cleanly(env, monkeypatch):
    def interrupted(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "find_leads", interrupted)
    result = runner.invoke(cli.app, SEARCH)
    assert result.exit_code == 130
    assert "resumes" in result.output
    assert not (env / "leads.csv").exists()


def test_unknown_format_is_an_error(env):
    result = runner.invoke(cli.app, [*SEARCH, "--format", "xml"])
    assert result.exit_code != 0


def test_verify_needs_a_key(env, monkeypatch):
    monkeypatch.delenv("MILLIONVERIFIER_API_KEY", raising=False)
    for flag in ("--verify", "--only-verified"):
        result = runner.invoke(cli.app, [*SEARCH, flag])
        assert result.exit_code == 1
        assert "MILLIONVERIFIER_API_KEY" in result.output
    assert not (env / "leads.csv").exists()


def test_verify_flags(env, monkeypatch):
    from test_pipeline import FakeVerifier

    from prospektor.core import pipeline

    verifier = FakeVerifier({"info@smile.com.au": "ok", "reception@baydental.com.au": "catch_all"})
    monkeypatch.setattr(pipeline, "make_verifier", lambda: verifier)

    result = runner.invoke(cli.app, [*SEARCH, "--verify"])
    assert result.exit_code == 0, result.output
    assert "Verified 2 emails (fake 2), 0 more from cache" in result.output
    assert "1 ok, 1 catch_all" in result.output
    rows = list(csv.DictReader((env / "leads.csv").open(encoding="utf-8")))
    assert [(row["emails"], row["email_verified"]) for row in rows] == [
        ("info@smile.com.au", "ok"),
        ("", ""),
        ("reception@baydental.com.au", "catch_all"),
    ]
    assert rows[0]["email_fetched"] and rows[0]["phone_fetched"]

    result = runner.invoke(cli.app, [*SEARCH, "--only-verified"])
    assert result.exit_code == 0, result.output
    assert "Verified 0 emails, 2 more from cache" in result.output
    rows = list(csv.DictReader((env / "leads.csv").open(encoding="utf-8")))
    assert [row["emails"] for row in rows] == ["info@smile.com.au", "", ""]
