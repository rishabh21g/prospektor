"""The customer-key step of the email waterfall.

After the free steps, a lead whose email stop condition is unmet is put to the organisation's own
providers, in the documented order, until one satisfies it. What a provider returns is stored under
its name and the organisation's connection, and nowhere else. One provider failing never fails the lead.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Protocol

from prospektor.core.models import Contact, Lead
from prospektor.pipeline.models import EnrichOutcome, Removed, Search
from prospektor.pipeline.ports import Ports
from prospektor.pipeline.rules import keep_emails
from prospektor.sources.enrichment import ENRICH_ORDER, Enrichment, LeadView

logger = logging.getLogger(__name__)

VERIFIED_EMAIL = "verified_email"  # the credit metric of `stages.enrich`: one claim for the new addresses


class PlaceEnricher(Protocol):
    """One customer-key provider, bound to the task: the organisation's credential, its gate and its caps.

    `workers.place_enrich` builds it; the stage never sees the connector or the key.
    """

    name: str  # the connector name the values are stored under
    connection_id: str  # the organisation's connection whose credential fetched them
    stopped: str | None  # why it will answer no further lead of this task, once it will not

    async def enrich(self, lead: LeadView) -> Enrichment | None:
        """None when the provider knows nothing, or was not asked (a cap, a refusal)."""
        ...


def ordered(enrichers: tuple[PlaceEnricher, ...]) -> list[PlaceEnricher]:
    rank = {name: index for index, name in enumerate(ENRICH_ORDER)}
    return sorted(enrichers, key=lambda enricher: (rank.get(enricher.name, len(rank)), enricher.name))


def _view(search: Search, lead: Lead) -> LeadView:
    # A person's address is personal: it is looked up only for a search that keeps personal addresses.
    return LeadView(
        name=lead.name, domain=lead.domain, website=lead.website, country=lead.country, people=search.include_personal
    )


def _contacts(values, source: str, known: set[str], *, mx: bool | None = None) -> list[Contact]:
    return [
        Contact(value=value.value, source=source, kind=value.kind, mx=mx, fetched=value.fetched_at.isoformat())
        for value in {value.value: value for value in values}.values()
        if value.value not in known
    ]


async def _verified(search: Search, emails: list[Contact], ports: Ports, outcome: EnrichOutcome) -> list[Contact]:
    """The verifier's answer on addresses a provider returned, when the search asked for verification.

    The answer about an address is the platform's own, so it is cached and charged like any other.
    """
    if not (emails and search.verifies and ports.emails):
        return emails
    if ports.claim is not None and not await ports.claim(VERIFIED_EMAIL, len(emails)):
        outcome.verify_skipped_budget += len(emails)
        return emails
    answers = await asyncio.gather(*(ports.emails.check(email.value) for email in emails))
    outcome.verification |= {email.value: answer.origin for email, answer in zip(emails, answers)}
    outcome.billable_emails += [
        email.value
        for email, answer in zip(emails, answers)
        if answer.origin != "failed" and answer.status != "unknown"
    ]
    return [
        email.model_copy(update={"verification": answer.status, "verified_by": answer.verifier})
        for email, answer in zip(emails, answers)
    ]


async def _attach(
    search: Search, lead: Lead, emails: list[Contact], enricher: PlaceEnricher, found: Enrichment, ports: Ports,
    outcome: EnrichOutcome,
) -> list[Contact]:  # fmt: skip
    """Store one provider's answer on the lead. Returns the addresses it added."""
    new = _contacts(found.emails, enricher.name, {email.value for email in emails})
    # Suppression and the personal-email rule come before the verifier and before anything is stored.
    new = keep_emails(lead.model_copy(update={"emails": new}), ports.suppression, search.include_personal, Removed()).emails
    if new:
        mx = await ports.check_mx(lead.domain)
        new = [email.model_copy(update={"mx": mx}) for email in new]
    new = await _verified(search, new, ports, outcome)
    phones = _contacts(found.phones, enricher.name, {phone.value for phone in lead.phones})
    await ports.leads.add_enrichment(
        search.id, lead.id, enricher.name,
        connection_id=enricher.connection_id, record_id=found.record_id, phones=phones, emails=new,
        attributes=found.attributes,
    )  # fmt: skip
    outcome.source_values[enricher.name] = len(new) + len(phones)
    if new and not lead.emails and not emails and ports.mail_profile:
        # The lead had no address, so the mail set-up of its domain was not read yet.
        mail = await ports.mail_profile(lead.domain)
        if mail is not None:
            await ports.leads.set_mail(search.id, lead.id, mail)
    return new


async def customer_key_step(
    search: Search,
    lead: Lead,
    emails: list[Contact],
    ports: Ports,
    outcome: EnrichOutcome,
    satisfied: Callable[[Search, list[Contact]], bool],
) -> list[Contact]:
    """Ask the organisation's providers in order while the lead has no address it can use.

    Returns the lead's addresses as they are afterwards.
    """
    if not ports.enrichers or not lead.domain or ports.suppression.blocks_site(lead.website):
        return emails
    done: set[str] | None = None
    for enricher in ordered(ports.enrichers):
        if satisfied(search, emails):
            break
        if done is None:
            done = await ports.leads.enriched_by(search.id, lead.id)
        # A repeat of the task does not pay for a lead the provider already answered.
        if enricher.name in done:
            continue
        try:
            found = await enricher.enrich(_view(search, lead))
        except Exception as error:
            # The reason only: a provider's error text can carry the request, credential included.
            logger.warning("%s gave no answer for a lead (%s)", enricher.name, type(error).__name__)
            outcome.source_failed.append(enricher.name)
            found = None
        if found is not None:
            emails = [*emails, *await _attach(search, lead, emails, enricher, found, ports, outcome)]
        if enricher.stopped:
            outcome.source_stopped[enricher.name] = enricher.stopped
    return emails
