"""merge: fold a lead's cached site result into its contacts. The only writer of crawled contacts."""

from prospektor.core.merge import drop_sibling_branches, merge_site
from prospektor.core.models import Contact, Lead, SiteResult
from prospektor.pipeline.models import MergeOutcome, Removed, Search
from prospektor.pipeline.ports import Ports
from prospektor.pipeline.rules import keep_emails
from prospektor.pipeline.stages.crawl import crawlable


def _dataset_values(lead: Lead) -> Lead:
    """The lead without what an earlier merge added, so merging again gives the same answer."""
    return lead.model_copy(
        update={
            "emails": [email for email in lead.emails if email.source != "crawl"],
            "phones": [phone for phone in lead.phones if phone.source != "crawl"],
        }
    )


def _keep_answers(emails: list[Contact], before: list[Contact]) -> list[Contact]:
    """MX and verification answers an address already has survive a repeated merge."""
    known = {email.value: email for email in before}
    return [
        email.model_copy(update={"mx": known[email.value].mx, "verification": known[email.value].verification})
        if email.value in known
        else email
        for email in emails
    ]


async def merge(search: Search, lead_id: str, ports: Ports, *, crawl_failed: bool = False) -> MergeOutcome:
    """crawl_failed is set when the lead's crawl ended in an error, which is never cached.

    A site with no cache row (the crawl failed, or the row expired) merges as a crawl error.
    """
    lead = await ports.leads.get(search.id, lead_id)
    if lead is None or not crawlable(lead):
        return MergeOutcome()
    site = None if crawl_failed else await ports.sites.get(lead.website)
    site = site or SiteResult(url=lead.website, status="error")

    removed = Removed()
    merged = merge_site(_dataset_values(lead), site)
    merged = drop_sibling_branches(merged, await ports.scratch.postcodes(search.id))
    # Again, for the emails the crawl added.
    merged = keep_emails(merged, ports.suppression, search.include_personal, removed)
    await ports.leads.set_contacts(
        search.id,
        lead_id,
        phones=merged.phones,
        emails=_keep_answers(merged.emails, lead.emails),
        crawl_status=merged.crawl_status,
        site_text=merged.site_text,
    )
    return MergeOutcome(crawl_status=merged.crawl_status, removed=removed)
