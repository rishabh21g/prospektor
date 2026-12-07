from collections import Counter
from enum import Enum
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated

import typer

from prospektor.ai.client import MissingAPIKey
from prospektor.ai.outreach import DEFAULT_TONE
from prospektor.core.export import WRITERS
from prospektor.core.pipeline import DEFAULT_MIN_CONFIDENCE, find_leads, prospektor_home
from prospektor.core.suppression import Suppression
from prospektor.discovery.categories import UnknownCategory
from prospektor.discovery.geocode import RegionNotFound, parse_radius
from prospektor.verify.provider import STATUSES, MissingVerifierKey

app = typer.Typer(no_args_is_help=True, add_completion=False)
suppress_app = typer.Typer(
    no_args_is_help=True,
    help="Manage the suppression list: emails and domains that must never appear in output.",
)
app.add_typer(suppress_app, name="suppress")

NOTICE = """\
Before you contact anyone on these lists: you are responsible for complying with the outreach
and privacy law that applies to you and to the recipient, for example the Australian Spam Act
2003, GDPR and UK PECR, Canada's CASL and the US CAN-SPAM Act. Honour opt-outs with
`prospektor suppress add`. This is a reminder, not legal advice. It is shown once.
"""
_NOTICE_MARKER = "notice-shown"


class Format(str, Enum):
    csv = "csv"
    json = "json"


def _show_version(wanted: bool) -> None:
    if not wanted:
        return
    try:
        typer.echo(f"prospektor {version('prospektor')}")
    except PackageNotFoundError:
        typer.echo("prospektor (version unknown: not installed as a package)")
    raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", callback=_show_version, is_eager=True, help="Show the version and exit.")
    ] = False,
) -> None:
    """Prospektor: find local businesses by region and category."""


def _first_use_notice(home: Path) -> None:
    marker = home / _NOTICE_MARKER
    if marker.exists():
        return
    typer.echo(NOTICE, err=True)
    home.mkdir(parents=True, exist_ok=True)
    marker.touch()


def _share(count: int, total: int) -> str:
    return f"{count} ({100 * count / total:.0f}%)" if total else "0"


@app.command()
def search(
    category: Annotated[str, typer.Argument(help="Business type, e.g. 'dentist'. Comma-separate several.")],
    region: Annotated[str, typer.Option(help="Place name ('Sydney NSW') or 'lat,lng'.")],
    radius: Annotated[str | None, typer.Option(help="Radius around the region centre, e.g. '25km'.")] = None,
    out: Annotated[
        Path | None, typer.Option(help="File to write; a .json name writes JSON. Defaults to leads.csv or leads.json.")
    ] = None,
    format: Annotated[
        Format | None, typer.Option(help="Output format. Defaults to the --out extension, else csv.")
    ] = None,
    limit: Annotated[int | None, typer.Option(help="Keep only the top N leads by confidence.")] = None,
    crawl: Annotated[bool, typer.Option(help="Crawl each business website for emails and phones.")] = True,
    min_confidence: Annotated[
        float, typer.Option(help="Drop Overture records below this confidence (0-1).")
    ] = DEFAULT_MIN_CONFIDENCE,
    include_personal: Annotated[
        bool, typer.Option("--include-personal", help="Keep personal-looking emails (jane.smith@), dropped by default.")
    ] = False,
    icp: Annotated[
        str | None,
        typer.Option(
            help="Your ideal customer in plain words. Scores each lead 0-100 with your AI provider, "
            "or with rules when none is set."
        ),
    ] = None,
    offer: Annotated[str | None, typer.Option(help="What you sell, used when drafting openers.")] = None,
    tone: Annotated[str, typer.Option(help="Tone for the drafted openers.")] = DEFAULT_TONE,
    icp_from: Annotated[
        str | None,
        typer.Option("--icp-from", help="Your own website: read it to fill in --icp, --offer and --tone when not given."),
    ] = None,
    draft: Annotated[
        bool,
        typer.Option(
            "--draft",
            help="Draft a first email for each lead scoring 60 or more: adds draft_subject and draft_body, "
            "only for drafts that pass the checks. Needs --icp or --icp-from.",
        ),
    ] = False,
    sender_name: Annotated[str | None, typer.Option(help="Your name, to sign drafted emails.")] = None,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify",
            help="Check every email with the verifiers whose keys are set (MILLIONVERIFIER_API_KEY, "
            "ZEROBOUNCE_API_KEY, NEVERBOUNCE_API_KEY; PROSPEKTOR_EMAIL_VERIFIERS picks and orders them).",
        ),
    ] = False,
    find_emails: Annotated[
        bool,
        typer.Option(
            help="Ask the email finders whose keys are set (PROSPEKTOR_EMAIL_FINDERS) for a business the crawl "
            "left without an address. Needs a verifier key too.",
        ),
    ] = True,
    browser: Annotated[
        bool,
        typer.Option(
            "--browser",
            help="Retry blocked sites in a headless browser. Slower; needs `uv sync --extra browser` "
            "and `playwright install chromium`.",
        ),
    ] = False,
    only_verified: Annotated[
        bool, typer.Option("--only-verified", help="Keep only emails the verifier accepted. Implies --verify.")
    ] = False,
) -> None:
    """Find businesses in a region and write them to a CSV or JSON file."""
    if format is None:
        format = Format.json if out and out.suffix.lower() == ".json" else Format.csv
    out = out or Path(f"leads.{format.value}")

    _first_use_notice(prospektor_home())
    if icp_from:
        icp, offer, tone = _icp_from_site(icp_from, icp, offer, tone)
    if draft and not icp:
        typer.secho("--draft needs --icp or --icp-from: drafts go to the leads that score 60 or more.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    try:
        result = find_leads(
            category,
            region,
            radius_km=parse_radius(radius) if radius else None,
            min_confidence=min_confidence,
            limit=limit,
            crawl=crawl,
            on_status=typer.echo,
            include_personal=include_personal,
            icp=icp,
            offer=offer,
            tone=tone,
            verify=verify,
            only_verified=only_verified,
            browser=browser,
            find_emails=find_emails,
        )
    except (UnknownCategory, RegionNotFound, MissingAPIKey, MissingVerifierKey, ValueError) as error:
        typer.secho(str(error), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        typer.secho(
            "\nInterrupted; nothing was written. Sites already crawled are cached, "
            "so re-running the same command resumes where it stopped.",
            fg=typer.colors.YELLOW,
            err=True,
        )
        raise typer.Exit(130) from None

    leads = result.leads
    drafts, drafted_by = _drafts(leads, offer, sender_name, tone) if draft else ({}, None)
    WRITERS[format.value](leads, out, drafts)
    typer.echo(f"Found {result.found} records, {len(leads)} after dedupe" + (" and limit" if limit else ""))
    typer.echo(f"  with website: {_share(sum(1 for lead in leads if lead.website), len(leads))}")
    phones = sum(1 for lead in leads if lead.phones)
    emails = sum(1 for lead in leads if lead.emails)
    if crawl:
        outcomes = ", ".join(f"{count} {status}" for status, count in sorted(result.crawl_statuses.items()))
        typer.echo(f"Crawled {sum(result.crawl_statuses.values())} websites: {outcomes}")
        typer.echo(f"  with phone:   {_share(phones, len(leads))}, was {_share(result.phones_before_crawl, len(leads))}")
        typer.echo(f"  with email:   {_share(emails, len(leads))}, was {_share(result.emails_before_crawl, len(leads))}")
        deliverable = sum(1 for lead in leads if any(email.mx for email in lead.emails))
        typer.echo(f"  with an email whose domain accepts mail: {_share(deliverable, len(leads))}")
    else:
        typer.echo(f"  with phone:   {_share(phones, len(leads))}")
        typer.echo(f"  with email:   {_share(emails, len(leads))}")
    if verify or only_verified:
        typer.echo(
            f"Verified {result.verified} emails{_by(leads)}, {result.verified_cached} more from cache"
            + (f"; {result.verify_failed} lookups failed and are marked unknown" if result.verify_failed else "")
        )
        if only_verified:
            typer.echo("  kept only the emails it accepted")
        else:
            counts = Counter(email.verification for lead in leads for email in lead.emails)
            typer.echo("  " + ", ".join(f"{counts[status]} {status}" for status in STATUSES if counts[status]))
    found = Counter(email.source for lead in leads for email in lead.emails if email.source not in _OWN_SOURCES)
    if found:
        typer.echo("Emails from finders: " + ", ".join(f"{count} {name}" for name, count in sorted(found.items())))
    if icp:
        typer.echo(f"Scored {result.scored} leads and drafted {result.openers} openers (${result.ai_cost_usd:.2f})")
        if result.ai_failed:
            typer.echo(f"  {result.ai_failed} scoring or drafting calls failed and were left blank")
    if draft:
        typer.echo(f"Drafted {len(drafts)} emails that passed the checks, " + (f"with {drafted_by}" if drafted_by else "from a template (no AI provider)"))
    typer.echo(f"Wrote {out}")


# Where an address came from when no finder found it: Overture, or the business's own site.
_OWN_SOURCES = frozenset({"overture", "crawl"})


def _by(leads) -> str:
    """Which verifiers answered in this run, e.g. ` (millionverifier 3, zerobounce 1)`."""
    counts = Counter(email.verified_by for lead in leads for email in lead.emails if email.verified_by)
    named = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
    return f" ({named})" if named else ""


def _icp_from_site(url: str, icp: str | None, offer: str | None, tone: str) -> tuple[str, str | None, str]:
    """Read the user's own site; what they passed on the command line wins over what the site says."""
    from prospektor.ai.llm import LLMError
    from prospektor.ai.local import read_icp_now
    from prospektor.ai.site_profile import SiteUnreadable

    try:
        built = read_icp_now(url)
    except (ValueError, SiteUnreadable, LLMError) as error:
        typer.secho(f"Could not read {url}: {error}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    profile = built.profile
    how = "by the model" if built.generated_by == "model" else "from its title and description (no AI provider)"
    typer.echo(f"Read {built.pages_read} pages of {built.url}, {how}")
    typer.echo(f"  sells: {profile.product}")
    if profile.target_categories:
        typer.echo(f"  to: {', '.join(profile.target_categories)}")
    return icp or profile.icp_text(), offer or profile.offer, profile.tone if tone == DEFAULT_TONE else tone


def _drafts(leads: list, offer: str | None, sender_name: str | None, tone: str) -> tuple[dict, str | None]:
    from prospektor.ai.llm import LLMRefused
    from prospektor.ai.local import draft_columns
    from prospektor.ai.writer import SenderProfile

    try:
        columns, _, model = draft_columns(leads, SenderProfile(offer=offer, name=sender_name), tone)
    except LLMRefused as error:
        typer.secho(f"The AI provider refused the key, so no emails were drafted: {error}", fg=typer.colors.YELLOW, err=True)
        return {}, None
    return columns, model


def _change_suppression(value: str, add: bool) -> None:
    suppression = Suppression(prospektor_home())
    try:
        kind, changed = suppression.add(value) if add else suppression.remove(value)
    except ValueError as error:
        typer.secho(str(error), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from None
    if add:
        typer.echo(f"Suppressed {kind}" if changed else f"That {kind} was already suppressed")
    else:
        typer.echo(f"Removed {kind} from the suppression list" if changed else f"That {kind} was not on the list")
    typer.echo(f"{len(suppression)} entries in total")


@suppress_app.command("add")
def suppress_add(
    value: Annotated[str, typer.Argument(help="An email address, or a domain such as 'example.com'.")],
) -> None:
    """Never output this email, or anything on this domain.

    A domain removes every email on it (subdomains included) and any business whose website is on it.
    """
    _change_suppression(value, add=True)


@suppress_app.command("remove")
def suppress_remove(
    value: Annotated[str, typer.Argument(help="The email address or domain exactly as it was added.")],
) -> None:
    """Take an email or domain off the suppression list."""
    _change_suppression(value, add=False)


@suppress_app.command("list")
def suppress_list() -> None:
    """Show how many entries are suppressed, and their hashes.

    Entries are stored only as SHA-256 hashes, so the original emails and domains cannot be shown.
    To check one value, add it again: you will be told if it was already suppressed.
    """
    entries = Suppression(prospektor_home()).entries()
    emails = sum(1 for kind, _ in entries if kind == "email")
    typer.echo(f"{emails} emails and {len(entries) - emails} domains suppressed (stored as SHA-256 hashes)")
    for kind, digest in entries:
        typer.echo(f"  {kind:<6} {digest}")
