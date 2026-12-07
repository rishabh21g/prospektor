"""The AI features run inline, for the CLI and the MCP server: no account, no queue, the model from the environment.

Each run builds its own model client, so an HTTP client is never carried from one event loop to the next.
"""

import asyncio
from collections.abc import Callable, Sequence
from typing import Any

from prospektor.ai.client import LLMClient, make_client
from prospektor.ai.drafting import LeadDraft, draft_for_lead, draft_leads
from prospektor.ai.llm import Usage
from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE
from prospektor.ai.prices import cost_usd
from prospektor.ai.site_profile import IcpBuild, build_icp_from_site
from prospektor.ai.writer import SenderProfile
from prospektor.core.models import Lead
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site

ClientFactory = Callable[[], LLMClient | None]
DRAFT_COLUMNS = ("draft_subject", "draft_body")


async def read_icp(url: str, clients: ClientFactory | None = None, fetcher: Fetcher | None = None) -> IcpBuild:
    """The profile of the user's own site. Raises ValueError, SiteUnreadable, or a refused key."""
    return await build_icp_from_site(url, (clients or make_client)(), fetcher)


def read_icp_now(url: str, clients: ClientFactory | None = None) -> IcpBuild:
    return asyncio.run(read_icp(url, clients))


def draft_columns(
    leads: Sequence[Lead],
    sender: SenderProfile,
    tone: str = DEFAULT_TONE,
    clients: ClientFactory | None = None,
    threshold: int = DEFAULT_THRESHOLD,
) -> tuple[dict[str, dict[str, str]], Usage, str | None]:
    """`draft_subject` and `draft_body` for each lead scored at or above `threshold` whose draft passed the gate.

    Returns the columns by lead id, the tokens spent, and the model that wrote them (None: templates)."""
    client = (clients or make_client)()
    drafts, used = asyncio.run(draft_leads(leads, sender, tone, client, threshold=threshold))
    columns = {lead_id: {"draft_subject": result.draft.subject, "draft_body": result.draft.body} for lead_id, result in drafts.items()}
    return columns, used, client.model if client is not None else None


async def draft_for_business(
    business: Lead,
    sender: SenderProfile,
    tone: str = DEFAULT_TONE,
    *,
    notes: Sequence[str] = (),
    sequence: bool = False,
    read_website: bool = True,
    clients: ClientFactory | None = None,
    fetcher: Fetcher | None = None,
) -> tuple[LeadDraft, str | None]:
    """A draft for a business the caller describes. Its website, when given, is crawled (robots rules
    and all) so the email can rest on what the site says. Returns the draft and the crawl's status."""
    status = None
    if read_website and business.website:
        own = fetcher is None
        fetcher = fetcher or Fetcher()
        try:
            site = await crawl_site(business.website, fetcher, Robots(fetcher), delay=0.5)
        finally:
            if own:
                await fetcher.aclose()
        status = site.status
        if site.text:
            business = business.model_copy(update={"site_text": site.text})
    drafted = await draft_for_lead(business, sender, tone, (clients or make_client)(), sequence=sequence, extra_facts=notes)
    return drafted, status


def usage_summary(used: Usage, model: str | None) -> dict[str, Any]:
    """What a local run spent, for a status line or a tool result."""
    cost = cost_usd(model or "", used.input_tokens, used.output_tokens, used.cache_read_tokens, used.cache_write_tokens)
    return used.model_dump() | {"model": model, "est_cost_usd": None if cost is None else round(cost, 4)}
