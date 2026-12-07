"""The AI features where a person or an agent reaches them locally: the CLI's --icp-from and --draft, and
the MCP server's build_icp and draft_email. No account, no network: the sites are httpx.MockTransport."""

import asyncio
import csv
import json

import httpx
import pytest
from ai_fakes import FakeLLM
from mcp import Client
from test_minimal_install import _import_without_server
from test_pipeline import fake_crawl, home  # noqa: F401  (fixture: a home with a local Overture cache)
from typer.testing import CliRunner

from prospektor import cli
from prospektor.ai import local, site_profile
from prospektor.core import pipeline
from prospektor.crawl.fetch import Fetcher
from prospektor.interfaces import mcp_server

runner = CliRunner()
SEARCH = ["search", "dentist", "--region", "-33.8688,151.2093", "--radius", "5km"]
OWN_SITE = {
    "/robots.txt": "User-agent: *\nAllow: /\n",
    "/": "<html><head><title>Slotfill</title><meta name='description' content='Fills cancelled dental appointments.'>"
    "</head><body><p>For dental clinics in Sydney.</p></body></html>",
}
DRAFT = {"subject": "cancelled slots", "body": "Hi, saw your clinic does implants. Would a short note help?", "facts_used": [1]}
UNFILLED = DRAFT | {"subject": "cancelled slots at {name}"}


def offline(pages: dict[str, str]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path not in pages:
            return httpx.Response(404, text="missing")
        return httpx.Response(200, text=pages[request.url.path], headers={"content-type": "text/html"})

    return lambda: Fetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), impersonate=False, retry_delay=0)


@pytest.fixture
def env(home, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROSPEKTOR_HOME", str(home))
    monkeypatch.chdir(home)
    fake_crawl(monkeypatch, emails=["hello@smile.com.au"], text="Dental implants and check-ups. Book online.")
    monkeypatch.setattr(pipeline, "make_client", lambda: None)
    monkeypatch.setattr(local, "make_client", lambda: None)
    monkeypatch.setattr(site_profile, "Fetcher", offline(OWN_SITE))
    return home


# --- CLI -----------------------------------------------------------------------------------------


def test_draft_needs_an_icp(env):
    result = runner.invoke(cli.app, [*SEARCH, "--draft"])
    assert result.exit_code == 1 and "--draft needs --icp or --icp-from" in result.output


def test_icp_from_a_website_scores_and_drafts_without_any_provider(env):
    result = runner.invoke(cli.app, [*SEARCH, "--icp-from", "slotfill.com.au", "--draft", "--sender-name", "Sam"])

    assert result.exit_code == 0, result.output
    assert "Read 1 pages of http://slotfill.com.au, from its title and description (no AI provider)" in result.output
    assert "No AI provider is configured" in result.output
    rows = list(csv.DictReader((env / "leads.csv").open(encoding="utf-8")))
    assert {"draft_subject", "draft_body"} <= set(rows[0])
    drafted = [row for row in rows if row["draft_body"]]
    assert drafted and all(row["draft_body"].endswith("Sam") and row["draft_subject"] for row in drafted)
    assert all(int(row["icp_score"]) >= 60 for row in drafted)
    assert f"Drafted {len(drafted)} emails that passed the checks, from a template (no AI provider)" in result.output


def test_drafts_from_a_model_land_in_the_json_too(env, monkeypatch):
    monkeypatch.setattr(local, "make_client", lambda: FakeLLM(DRAFT))
    out = env / "leads.json"
    result = runner.invoke(cli.app, [*SEARCH, "--icp", "dental clinics", "--draft", "--out", str(out)])

    assert result.exit_code == 0, result.output
    leads = json.loads(out.read_text(encoding="utf-8"))
    drafted = [lead for lead in leads if lead.get("draft_subject")]
    assert drafted and drafted[0]["draft_subject"] == DRAFT["subject"] and "with fake-model" in result.output


def test_a_site_that_cannot_be_read_stops_before_the_search(env, monkeypatch):
    monkeypatch.setattr(site_profile, "Fetcher", offline({"/robots.txt": "User-agent: *\nDisallow: /\n"}))
    result = runner.invoke(cli.app, [*SEARCH, "--icp-from", "slotfill.com.au"])
    assert result.exit_code == 1 and "could not be read (robots)" in result.output


# --- MCP -----------------------------------------------------------------------------------------


def call(tool, arguments):
    async def run():
        async with Client(mcp_server.mcp) as client:
            return await client.call_tool(tool, arguments)

    return asyncio.run(run())


def test_the_ai_tools_are_listed_with_their_inputs():
    async def run():
        async with Client(mcp_server.mcp) as client:
            return {tool.name: tool for tool in (await client.list_tools()).tools}

    tools = asyncio.run(run())
    assert tools["build_icp"].input_schema["required"] == ["url"]
    assert tools["draft_email"].input_schema["required"] == ["name"]
    assert {"offer", "website", "notes", "sequence"} <= set(tools["draft_email"].input_schema["properties"])


def test_build_icp_returns_a_profile_ready_for_search_leads(monkeypatch, tmp_path):
    monkeypatch.setenv("PROSPEKTOR_HOME", str(tmp_path))
    monkeypatch.setattr(site_profile, "Fetcher", offline(OWN_SITE))
    monkeypatch.setattr(local, "make_client", lambda: None)
    result = call("build_icp", {"url": "https://slotfill.com.au"})

    body = result.structured_content
    assert not result.is_error and body["generated_by"] == "heuristic" and body["pages_read"] == 1
    assert body["product"] == "Fills cancelled dental appointments." and body["icp"].startswith("Local businesses")
    assert call("build_icp", {"url": "http://localhost/"}).is_error


def test_draft_email_reads_the_website_and_grounds_the_email(monkeypatch, tmp_path):
    monkeypatch.setenv("PROSPEKTOR_HOME", str(tmp_path))
    site = {"/robots.txt": "", "/": "<html><body><h1>Smile Dental</h1><p>Implants in Parramatta.</p></body></html>"}
    monkeypatch.setattr(local, "Fetcher", offline(site))
    model = FakeLLM(UNFILLED)
    monkeypatch.setattr(local, "make_client", lambda: model)
    result = call("draft_email", {"name": "Smile Dental", "website": "smile.com.au", "notes": ["Opened a second clinic"]})

    body = result.structured_content
    assert not result.is_error and body["generated_by"] == "model" and body["website_read"] == "ok"
    assert body["gate"]["passed"] is False and any("merge tags" in issue for issue in body["gate"]["issues"])
    prompt = model.calls[0]["prompt"]
    assert "Implants in Parramatta" in prompt and "Noted by the sender: Opened a second clinic" in prompt
    assert body["usage"]["requests"] == 2 and body["usage"]["model"] == "fake-model"


def test_draft_email_refuses_a_suppressed_site(monkeypatch, tmp_path):
    from prospektor.core.suppression import Suppression

    monkeypatch.setenv("PROSPEKTOR_HOME", str(tmp_path))
    Suppression(tmp_path).add("smile.com.au")
    result = call("draft_email", {"name": "Smile Dental", "website": "https://smile.com.au"})
    assert result.is_error and "suppression list" in result.content[0].text


def test_what_the_cli_and_mcp_import_lazily_needs_no_server_extra():
    result = _import_without_server("prospektor.ai.local", "prospektor.ai.client", "prospektor.ai.openai_compatible")
    assert result.returncode == 0, result.stderr
