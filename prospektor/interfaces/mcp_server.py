"""MCP server: lets Claude and other MCP clients call Prospektor over stdio."""

import asyncio
from typing import Annotated, Any

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from prospektor.ai.client import MissingAPIKey
from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE
from prospektor.core import pipeline
from prospektor.core.emails import email_kind
from prospektor.core.models import Contact, Lead, SearchResult
from prospektor.core.normalize import clean_url, domain_of, e164, unique
from prospektor.core.suppression import Suppression
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site
from prospektor.discovery.categories import UnknownCategory
from prospektor.discovery.geocode import RegionNotFound
from prospektor.verify.provider import MissingVerifierKey

DEFAULT_LIMIT = 50
# A tool call has to finish while the client is still waiting, so one call never crawls more than this.
MAX_LIMIT = 200

mcp = MCPServer(
    "prospektor",
    instructions=(
        "Prospektor finds local businesses by region and category from Overture Maps and reads each "
        "business's own website for the emails and phone numbers it publishes. Call estimate_leads "
        "first to size a search, then search_leads for the leads themselves. Pass search_leads an icp "
        "(a description of the ideal customer) to have each lead scored and given an outreach opener. "
        "With email finder and verifier keys in its environment, it also asks those providers, cheapest "
        "first, for businesses whose site published no address. Contacts are published "
        "business contacts, mostly shared inboxes; the user is responsible for contacting them lawfully."
    ),
    # stdout carries the protocol and stderr lands in the client's log, so keep per-request chatter out.
    log_level="WARNING",
)

Category = Annotated[
    str,
    Field(description="Business type in plain words, e.g. 'dentist' or 'plumber'. Comma-separate several."),
]
RegionText = Annotated[
    str,
    Field(description="Place name such as 'Sydney NSW' or 'Leeds, UK', or 'lat,lng' (which needs radius_km)."),
]
Radius = Annotated[
    float | None,
    Field(description="Search a circle of this radius around the region centre. Omit to use the place's bounds.", gt=0),
]


def _share(count: int, total: int) -> float:
    return round(count / total, 2) if total else 0.0


def _contact(contact: Contact) -> dict[str, Any]:
    # Only what a reader acts on; empty fields are dropped to keep results small.
    fields = contact.model_dump(
        include={"value", "kind", "source", "page", "mx", "verification", "verified_by"}, exclude_none=True
    )
    if contact.confirmed:
        fields["confirmed"] = True
    return fields


def _lead(lead: Lead) -> dict[str, Any]:
    address = ", ".join(unique([lead.address, lead.locality, lead.region, lead.postcode, lead.country]))
    fields = {
        "name": lead.name,
        "category": lead.category,
        "website": lead.website,
        "phones": [_contact(phone) for phone in lead.phones],
        "emails": [_contact(email) for email in lead.emails],
        "address": address or None,
        "crawl_status": lead.crawl_status,
        "score": lead.icp_score,
        "reasons": lead.icp_reasons,
        "angle": lead.outreach_angle,
        "opener": lead.outreach_opener,
    }
    return {key: value for key, value in fields.items() if value not in (None, [])}


def _region(result: SearchResult) -> dict[str, Any]:
    return result.region.model_dump(include={"name", "radius_km"}, exclude_none=True)


def _fill(leads: list[Lead]) -> dict[str, Any]:
    total = len(leads)
    website = sum(1 for lead in leads if lead.website)
    phone = sum(1 for lead in leads if lead.phones)
    email = sum(1 for lead in leads if lead.emails)
    return {
        "with_website": website,
        "with_phone": phone,
        "with_email": email,
        "fill_rates": {
            "website": _share(website, total),
            "phone": _share(phone, total),
            "email": _share(email, total),
        },
    }


async def _find(ctx: Context | None, category: str, region: str, **options) -> SearchResult:
    """Run the blocking pipeline in a worker thread, relaying its status lines as MCP progress."""
    loop = asyncio.get_running_loop()
    steps = 0

    def on_status(message: str) -> None:
        nonlocal steps
        steps += 1
        if ctx is not None:
            # Called from the worker thread; progress is best effort, so the result is not awaited.
            asyncio.run_coroutine_threadsafe(ctx.report_progress(steps, message=message.strip()), loop)

    try:
        return await asyncio.to_thread(pipeline.find_leads, category, region, on_status=on_status, **options)
    except UnknownCategory as error:
        hint = "Retry with one of the suggestions." if error.suggestions else "Try a more common business type."
        raise ToolError(f"{error} {hint}") from error
    except RegionNotFound as error:
        raise ToolError(
            f"{error}. Try a more specific place name including state or country ('Springfield, Illinois'), "
            "or pass 'lat,lng' with radius_km."
        ) from error
    except MissingAPIKey as error:
        raise ToolError(f"{error} Set it in the MCP server's environment, or search without icp.") from error
    except MissingVerifierKey as error:
        raise ToolError(f"{error} It goes in the MCP server's environment; or search without verify.") from error
    except ValueError as error:
        raise ToolError(str(error)) from error
    except httpx.HTTPError as error:
        raise ToolError(f"Network error while looking up the region: {error}. Try again shortly.") from error


@mcp.tool()
async def estimate_leads(
    category: Category, region: RegionText, radius_km: Radius = None, ctx: Context | None = None
) -> dict[str, Any]:
    """Count the businesses matching a category in a region, without crawling any website.

    Returns the resolved region, the matched categories, the number of unique businesses, and how
    many already have a website, phone or email on record. `crawlable_websites` is how many sites
    search_leads would visit to find more contacts. This is a count of leads, not a price: Prospektor
    has no billing. Use it before search_leads to check that the category and region resolve as
    intended and to choose a limit.

    Takes a few seconds, or about a minute the first time a region is used while its map data downloads.
    """
    result = await _find(ctx, category, region, radius_km=radius_km, crawl=False)
    leads = result.leads
    return {
        "region": _region(result),
        "categories": result.categories,
        "matching_records": result.found,
        "businesses": len(leads),
        **_fill(leads),
        "crawlable_websites": sum(1 for lead in leads if lead.domain),
    }


@mcp.tool()
async def search_leads(
    category: Category,
    region: RegionText,
    radius_km: Radius = None,
    limit: Annotated[
        int, Field(description="Most leads to return, best data confidence first.", ge=1, le=MAX_LIMIT)
    ] = DEFAULT_LIMIT,
    crawl: Annotated[
        bool, Field(description="Visit each business's own website for emails and phones. False is much faster.")
    ] = True,
    icp: Annotated[
        str | None,
        Field(
            description="Ideal customer in plain words, e.g. 'family dental practices with 2+ dentists and no "
            "online booking'. When given, each lead is scored 0-100 against it. Needs crawl=true."
        ),
    ] = None,
    offer: Annotated[
        str | None, Field(description="What the user sells, used to write the openers. Only used with icp.")
    ] = None,
    tone: Annotated[str, Field(description="Tone for the openers. Only used with icp.")] = DEFAULT_TONE,
    score_threshold: Annotated[
        int, Field(description="Leads scoring at least this get an outreach angle and opener.", ge=0, le=100)
    ] = DEFAULT_THRESHOLD,
    verify: Annotated[
        bool,
        Field(
            description="Ask an email verification service whether each address accepts mail; every email then "
            "carries `verification` and `verified_by`. Uses the credits of the user's verifier accounts."
        ),
    ] = False,
    only_verified: Annotated[
        bool, Field(description="Verify, then keep only the emails the verifier accepted ('ok'). Leads stay.")
    ] = False,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """Find local businesses of a category in a region, deduplicated, with website, phones, emails and address.

    Returns a summary (resolved region, matched categories, counts, fill rates, crawl outcomes) and
    up to `limit` leads. Each phone and email carries its `source` ('overture' map data, 'crawl'
    of the business's own site with the `page` it was found on, or the email finder that found it,
    such as 'anymailfinder'); emails also carry `kind`
    ('generic' shared inbox such as info@, or 'other') and `mx` (whether the domain accepts mail).
    Emails that look like a named person's and anything on the user's suppression list are left
    out, so most emails are shared inboxes. Coverage varies by country and category.

    Duration: a few seconds with crawl=false. With crawl=true allow roughly 1-3 minutes per 50
    leads on a first run (sites are fetched politely and robots.txt is respected); repeat runs are
    served from cache. Progress is reported while it runs. Call estimate_leads first to size the
    search, and prefer several small calls to one large one.

    With `icp`, each lead whose website could be read also gets `score` (0-100 fit) and `reasons`,
    and those at or above `score_threshold` get an `angle` and a two-to-three sentence `opener`
    drafted only from what the site says. Leads then come best fit first, unscored ones last, and
    the summary gains a `scoring` block. Scoring calls an AI model, which adds time and needs
    ANTHROPIC_API_KEY in the server's environment; openers are drafts for the user to review.

    With `verify` (or `only_verified`), each email also carries `verification`: 'ok' (the mailbox
    accepts mail), 'catch_all' (the domain accepts everything, so the mailbox is unconfirmed),
    'invalid', 'disposable' or 'unknown' (no answer). The summary gains a `verification` block.
    It needs a verifier key in the server's environment (MILLIONVERIFIER_API_KEY, ZEROBOUNCE_API_KEY or
    NEVERBOUNCE_API_KEY; with several, the cheapest is asked first and the next only when it cannot
    decide) and spends those accounts' credits; `verified_by` names the verifier that answered.

    With email finder keys in the environment (ANYMAILFINDER_API_KEY, ICYPEAS_API_KEY, HUNTER_API_KEY,
    FINDYMAIL_API_KEY, PROSPEO_API_KEY) and a verifier key, a business whose site published no address
    is put to the finders, cheapest first, and a found address is kept once the verifier accepts it.
    Finders that look up named people (Findymail, Prospeo) are not asked: this tool keeps no personal addresses.

    These are published business contacts for outreach. The user is legally responsible for how
    they contact them (for example CAN-SPAM, GDPR/PECR, the Australian Spam Act, do-not-call lists).
    """
    # Scoring and verification options are only passed along when they were asked for.
    scoring = {"icp": icp, "offer": offer, "tone": tone, "score_threshold": score_threshold} if icp else {}
    if verify or only_verified:
        scoring |= {"verify": True, "only_verified": only_verified}
    result = await _find(ctx, category, region, radius_km=radius_km, limit=limit, crawl=crawl, **scoring)
    leads = result.leads
    summary = {
        "region": _region(result),
        "categories": result.categories,
        "matching_records": result.found,
        "returned": len(leads),
        **_fill(leads),
    }
    if crawl:
        summary["crawl"] = {
            "outcomes": result.crawl_statuses,
            "with_phone_before": result.phones_before_crawl,
            "with_email_before": result.emails_before_crawl,
            "with_deliverable_email": sum(1 for lead in leads if any(email.mx for email in lead.emails)),
        }
    if icp:
        summary["scoring"] = {
            "scored": result.scored,
            "openers": result.openers,
            "failed": result.ai_failed,
            "cost_usd": result.ai_cost_usd,
        }
    if verify or only_verified:
        summary["verification"] = {
            "verified": result.verified,
            "from_cache": result.verified_cached,
            "failed": result.verify_failed,
            "with_verified_email": sum(1 for lead in leads if any(e.verification == "ok" for e in lead.emails)),
        }
    return {"summary": summary, "leads": [_lead(lead) for lead in leads]}


@mcp.tool()
async def enrich_site(
    url: Annotated[str, Field(description="A business's own website, e.g. 'https://smiledental.com.au'.")],
    country: Annotated[
        str | None,
        Field(description="Two-letter country code (e.g. 'AU') used to normalise local phone numbers."),
    ] = None,
) -> dict[str, Any]:
    """Crawl one business website and return the emails and phone numbers it publishes.

    Fetches the given page plus its contact/about pages (a handful of requests, usually 5-20
    seconds) and returns each email with its `kind` and the `page` it was found on, and each phone
    with its page. `status` is 'ok', 'robots' (the site disallows crawling, so nothing was fetched),
    'blocked' (bot protection) or 'error' (unreachable). Social and directory pages such as
    facebook.com are not crawled. Nothing is guessed: only contacts printed on the site are returned,
    minus emails that look like a named person's and anything on the user's suppression list.

    The user is legally responsible for how they contact these addresses and numbers.
    """
    url = clean_url(url)
    if not url or not url.startswith(("http://", "https://")):
        raise ToolError("url must be an http(s) address of a business website.")
    if not domain_of(url):
        raise ToolError(f"{url} is a shared host or not a website address; pass the business's own site.")

    # The same rules search_leads applies: a suppressed site is never fetched.
    suppression = Suppression(pipeline.prospektor_home())
    if suppression.blocks_site(url):
        raise ToolError(f"{url} is on the suppression list, so it was not crawled.")

    fetcher = Fetcher()
    try:
        site = await crawl_site(url, fetcher, Robots(fetcher))
    finally:
        await fetcher.aclose()

    phones = {}
    for found in site.phones:
        # Without a country only numbers written in international form can be normalised.
        phones.setdefault(e164(found.value, country.upper() if country else None) or found.value, found.page)
    return {
        "url": site.url,
        "status": site.status,
        "pages_read": site.pages,
        "emails": [
            {"value": found.value, "kind": kind, "page": found.page}
            for found in site.emails
            if (kind := email_kind(found.value)) != "personal" and not suppression.blocks_email(found.value)
        ],
        "phones": [{"value": value, "page": page} for value, page in phones.items()],
    }


@mcp.tool()
async def build_icp(
    url: Annotated[str, Field(description="The user's own website, e.g. 'https://example.com'.")],
) -> dict[str, Any]:
    """Read the user's own website and describe who they sell to: product, offer, target business
    categories and regions, tone, and who is not a fit. `icp` is ready to pass to search_leads as
    `icp`, and `offer` as `offer`.

    Reads the home page and a few pages such as pricing, services and customers (robots.txt is
    obeyed). Uses the model configured for this server; with none, the profile is only the site's
    own title and description (`generated_by: "heuristic"`).
    """
    from prospektor.ai.llm import LLMError
    from prospektor.ai.local import read_icp, usage_summary
    from prospektor.ai.site_profile import SiteUnreadable

    try:
        built = await read_icp(url)
    except ValueError as error:
        raise ToolError(f"{error}.") from error
    except SiteUnreadable as error:
        raise ToolError(f"{error}. Check the address, or describe the ideal customer in your own words.") from error
    except LLMError as error:
        raise ToolError(f"The AI provider failed: {error}") from error
    return {
        **built.profile.model_dump(),
        "icp": built.profile.icp_text(),
        "pages_read": built.pages_read,
        "generated_by": built.generated_by,
        "usage": usage_summary(built.usage, built.model),
    }


@mcp.tool()
async def draft_email(
    name: Annotated[str, Field(description="The business's name, as search_leads returned it.")],
    offer: Annotated[str | None, Field(description="What the sender sells, in a sentence.")] = None,
    category: Annotated[str | None, Field(description="Kind of business, e.g. 'dentist'.")] = None,
    locality: Annotated[str | None, Field(description="Town or suburb.")] = None,
    website: Annotated[str | None, Field(description="Its website; read so the email can rest on what it says.")] = None,
    notes: Annotated[list[str] | None, Field(description="Facts the sender knows about the business, one per item.")] = None,
    sender_name: Annotated[str | None, Field(description="Name to sign the email with.")] = None,
    tone: Annotated[str, Field(description="How the email should sound.")] = DEFAULT_TONE,
    sequence: Annotated[bool, Field(description="Also write a three-email sequence.")] = False,
) -> dict[str, Any]:
    """Draft a short first cold email to one business, grounded only in what is known about it.

    Every claim about the business comes from the given fields, the notes and its website's text;
    `facts_used` lists the facts the email relies on. `gate` is a deterministic check (length, links,
    placeholders, spam phrases); show the user `gate.issues` when it did not pass. With no model
    configured the draft is a plain template. Nothing is sent: the user reviews and sends it.

    The user is legally responsible for how they contact the business.
    """
    from prospektor.ai.llm import LLMRefused
    from prospektor.ai.local import draft_for_business, usage_summary
    from prospektor.ai.writer import SenderProfile

    site = clean_url(website) if website else None
    if site and Suppression(pipeline.prospektor_home()).blocks_site(site):
        raise ToolError(f"{site} is on the suppression list.")
    business = Lead(id="draft", name=name, category=category, locality=locality, website=site, lat=0, lng=0)
    try:
        drafted, read = await draft_for_business(
            business, SenderProfile(offer=offer, name=sender_name), tone, notes=notes or (), sequence=sequence
        )
    except LLMRefused as error:
        raise ToolError(f"The AI provider refused the key: {error}") from error
    result = drafted.result
    return {
        **result.draft.model_dump(),
        "gate": result.gate.model_dump(),
        "generated_by": result.generated_by,
        "website_read": read,
        "sequence": [step.model_dump() for step in drafted.sequence],
        "usage": usage_summary(drafted.usage, drafted.model),
    }


def main() -> None:
    mcp.run("stdio")


if __name__ == "__main__":
    main()
