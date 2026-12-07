"""finalize: the only_verified filter, the final order and the result."""

from prospektor.core.models import Lead, SearchResult
from prospektor.pipeline.events import SearchFinished
from prospektor.pipeline.models import Plan, Search, Tally
from prospektor.pipeline.ports import Ports
from prospektor.verify.run import only_accepted


async def _only_verified(search: Search, leads: list[Lead], ports: Ports) -> list[Lead]:
    kept = only_accepted(leads)
    for lead, filtered in zip(leads, kept):
        refused = [email.value for email in lead.emails if email not in filtered.emails]
        if refused:
            await ports.leads.remove_emails(search.id, lead.id, refused)
    return kept


def summary_of(result: SearchResult) -> dict:
    leads = result.leads
    return {
        "found": result.found,
        "leads": len(leads),
        "with_website": sum(1 for lead in leads if lead.website),
        "with_phone": sum(1 for lead in leads if lead.phones),
        "with_email": sum(1 for lead in leads if lead.emails),
    }


async def finalize(search: Search, plan: Plan, tally: Tally, ports: Ports, *, status: str = "done") -> SearchResult:
    """status is the terminal status the caller is about to record: `partial` for a search cut short."""
    leads = await ports.leads.list(search.id)
    if search.only_verified:
        leads = await _only_verified(search, leads, ports)
    if search.icp:
        # Best fit first; unscored leads keep their confidence order at the end.
        leads = sorted(leads, key=lambda lead: -1 if lead.icp_score is None else lead.icp_score, reverse=True)
        await ports.leads.set_order(search.id, [lead.id for lead in leads])
    result = SearchResult(
        region=plan.region,
        categories=plan.categories,
        found=tally.found,
        leads=leads,
        emails_before_crawl=tally.emails_before_crawl,
        phones_before_crawl=tally.phones_before_crawl,
        crawl_statuses=tally.crawl_statuses,
        scored=tally.scored,
        openers=tally.openers,
        ai_failed=tally.ai_failed,
        ai_cost_usd=round(tally.ai_cost_usd, 4),
        verified=tally.verified("verifier"),
        verified_cached=tally.verified("cache"),
        verify_failed=tally.verified("failed"),
    )
    await ports.events.emit(search.id, SearchFinished(status=status, summary=summary_of(result)))
    return result
