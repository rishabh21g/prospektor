"""The suppression and personal-email rules, applied when leads are resolved and again after each merge."""

from prospektor.core.models import Lead
from prospektor.pipeline.models import Removed
from prospektor.pipeline.ports import SuppressionList


def keep_emails(lead: Lead, suppression: SuppressionList, include_personal: bool, removed: Removed) -> Lead:
    """Drop suppressed emails, and personal emails unless they were asked for."""
    emails = []
    for email in lead.emails:
        if suppression.blocks_email(email.value):
            removed.suppressed_emails += 1
        elif email.kind == "personal" and not include_personal:
            removed.personal_emails += 1
        else:
            emails.append(email)
    return lead if len(emails) == len(lead.emails) else lead.model_copy(update={"emails": emails})


def apply_rules(
    leads: list[Lead], suppression: SuppressionList, include_personal: bool, removed: Removed
) -> list[Lead]:
    """Drop leads whose site is suppressed, then apply the email rules to the rest."""
    kept = []
    for lead in leads:
        if suppression.blocks_site(lead.website):
            removed.leads += 1
            continue
        kept.append(keep_emails(lead, suppression, include_personal, removed))
    return kept
