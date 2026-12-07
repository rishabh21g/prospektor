"""enrich: one lead's email waterfall. The MX check and the mail profile of its domain,
the verifier's answer on each address when asked for, and the platform's finders, cheapest first,
when that left the lead without an address it can use.

Between the two runs the customer-key step (`enrich_place`), which is `stages/customer_enrich.py`.
"""

import asyncio

from prospektor.core.emails import FREEMAIL_DOMAINS, email_domain, email_kind
from prospektor.core.models import Contact, Lead, MailProfile
from prospektor.crawl.enrich import _check_mx
from prospektor.pipeline.chain import links, names
from prospektor.pipeline.finding import is_personal
from prospektor.pipeline.models import Checked, EnrichOutcome, Removed, Search
from prospektor.pipeline.ports import EmailFinds, Finds, Ports
from prospektor.pipeline.rules import keep_emails
from prospektor.pipeline.stages.customer_enrich import customer_key_step
from prospektor.verify.provider import ACCEPTED

VERIFIED_EMAIL = "verified_email"
FOUND_EMAIL = "found_email"
# A blocked or disallowed site is exactly where the crawl could not look.
_CRAWLED = frozenset({"ok", "blocked", "robots"})
# A found address is attached only with one of these answers; no answer is not one.
_ATTACHED = frozenset({ACCEPTED, "catch_all"})
# A guessed address is attached only once the verifier says the mailbox is there.
_PROVEN = frozenset({ACCEPTED})


async def _granted(ports: Ports, metric: str, units: int) -> bool:
    return ports.claim is None or await ports.claim(metric, units)


async def _mx_checked(search: Search, lead: Lead, ports: Ports) -> list[Contact]:
    # The MX check belongs to the crawl: a search that skips the crawl skips it too.
    if not search.crawl:
        return lead.emails
    return (await _check_mx([lead], ports.check_mx))[0].emails


async def _answers(search: Search, lead: Lead, ports: Ports, outcome: EnrichOutcome) -> list[Checked]:
    if not (search.verifies and ports.emails and lead.emails):
        return []
    # One claim for all of the lead's addresses; refused, they stay unverified and are not charged.
    if not await _granted(ports, VERIFIED_EMAIL, len(lead.emails)):
        outcome.verify_skipped_budget = len(lead.emails)
        return []
    return list(await asyncio.gather(*(ports.emails.check(email.value) for email in lead.emails)))


def mail_domain(lead: Lead) -> str | None:
    """The domain whose mail set-up describes the business: its own, else that of its first address
    not at a public mail host."""
    if lead.domain:
        return lead.domain
    domains = (email_domain(email.value).lower() for email in lead.emails)
    return next((domain for domain in domains if domain and domain not in FREEMAIL_DOMAINS), None)


async def _mail(search: Search, lead: Lead, ports: Ports) -> MailProfile | None:
    domain = mail_domain(lead)
    if not (search.crawl and ports.mail_profile and domain):
        return None
    return await ports.mail_profile(domain)


async def _own_addresses(search: Search, lead: Lead, ports: Ports, outcome: EnrichOutcome) -> list[Contact]:
    """The MX and verification answers on the addresses the lead already has, stored."""
    # None of the three depends on another, so DNS and the verifier are asked at the same time.
    emails, answers, mail = await asyncio.gather(
        _mx_checked(search, lead, ports), _answers(search, lead, ports, outcome), _mail(search, lead, ports)
    )
    if answers:
        emails = [
            email.model_copy(update={"verification": answer.status, "verified_by": answer.verifier})
            for email, answer in zip(emails, answers)
        ]
    await ports.leads.set_emails(search.id, lead.id, emails)
    if mail is not None:
        await ports.leads.set_mail(search.id, lead.id, mail)
    outcome.verification = {email.value: answer.origin for email, answer in zip(emails, answers)}
    # An address with no answer is free; a cached answer is charged like a fresh one.
    outcome.billable_emails = [
        email.value
        for email, answer in zip(emails, answers)
        if answer.origin != "failed" and answer.status != "unknown"
    ]
    return emails


def satisfied(search: Search, emails: list[Contact]) -> bool:
    """The email stop condition: an accepted address when only those are delivered,
    else one whose domain is not known to refuse mail."""
    if search.only_verified:
        return any(email.verification == ACCEPTED for email in emails)
    return any(email.mx is not False for email in emails)


async def _findable(search: Search, lead: Lead, emails: list[Contact], ports: Ports) -> bool:
    """Every condition of the finder, the DNS question last."""
    finder = ports.finder
    if not (search.find_emails and finder and ports.emails):
        return False
    if not any(search.include_personal or not is_personal(link) for link in links(finder)):
        return False
    if satisfied(search, emails) or any(email.source in names(finder) for email in emails):
        return False
    if not lead.domain or lead.crawl_status not in _CRAWLED or ports.suppression.blocks_site(lead.website):
        return False
    # An unanswered DNS question counts as no MX.
    return await ports.check_mx(lead.domain) is True


def _candidates(search: Search, lead: Lead, finder: EmailFinds, finds: Finds, ports: Ports) -> list[Contact]:
    """The found addresses the lead does not have yet, after the suppression and personal-email rules."""
    known = {email.value for email in lead.emails}
    fetched = finds.checked.isoformat()
    new = [
        Contact(value=value, source=finder.name, kind=email_kind(value), mx=True, fetched=fetched)
        for value in dict.fromkeys(finds.emails)
        if value not in known
    ]
    probe = lead.model_copy(update={"emails": new})
    return keep_emails(probe, ports.suppression, search.include_personal, Removed()).emails


async def _asked(
    search: Search, lead: Lead, finder: EmailFinds, ports: Ports, outcome: EnrichOutcome
) -> list[Contact]:
    """One link of the chain: its addresses for the lead's domain that the verifier lets through."""
    finds = await finder.find(lead.domain)
    if finds is None:
        return []
    candidates = _candidates(search, lead, finder, finds, ports)
    answers = await asyncio.gather(*(ports.emails.check(email.value) for email in candidates))
    outcome.verification |= {email.value: answer.origin for email, answer in zip(candidates, answers)}
    # A guess is proven only by `ok`, and one proven guess is enough.
    wanted, most = (_PROVEN, 1) if finder.guessed else (_ATTACHED, None)
    kept = [
        email.model_copy(update={"verification": answer.status, "verified_by": answer.verifier})
        for email, answer in zip(candidates, answers)
        if answer.status in wanted
    ]
    return kept[:most]


async def _find(
    search: Search, lead: Lead, emails: list[Contact], ports: Ports, outcome: EnrichOutcome
) -> list[Contact]:
    """Ask the finders in order, cheapest first, until the stop condition is met, and attach what the
    verifier accepts. The find is charged; that check is not."""
    if not await _granted(ports, FOUND_EMAIL, 1):
        outcome.find_skipped_budget = 1
        return []
    outcome.finder_tried = True
    kept: list[Contact] = []
    for finder in links(ports.finder):
        if is_personal(finder) and not search.include_personal:
            continue
        taken = {email.value for email in kept}
        kept += [email for email in await _asked(search, lead, finder, ports, outcome) if email.value not in taken]
        if satisfied(search, [*emails, *kept]):
            break
    # The first address is the claim already made; the pool decides whether the others are kept.
    if len(kept) > 1 and not await _granted(ports, FOUND_EMAIL, len(kept) - 1):
        kept = sorted(kept, key=lambda email: email.verification != ACCEPTED)[:1]
    if kept:
        await ports.leads.add_emails(search.id, lead.id, kept)
        outcome.found_emails = [email.value for email in kept]
    return kept


async def enrich(search: Search, lead_id: str, ports: Ports) -> EnrichOutcome:
    """Runs after merge, so suppressed and left-out addresses are never sent to a provider."""
    outcome = EnrichOutcome()
    lead = await ports.leads.get(search.id, lead_id)
    if lead is None:
        return outcome
    emails = await _own_addresses(search, lead, ports, outcome) if lead.emails else []
    emails = await customer_key_step(search, lead, emails, ports, outcome, satisfied)
    if await _findable(search, lead, emails, ports):
        found = await _find(search, lead, emails, ports, outcome)
        if found and not lead.emails and ports.mail_profile:
            mail = await ports.mail_profile(lead.domain)
            if mail is not None:
                await ports.leads.set_mail(search.id, lead_id, mail)
    return outcome
