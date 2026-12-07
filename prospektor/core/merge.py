"""Fold what a site crawl found into a lead, keeping where each value came from."""

import re
from urllib.parse import urlsplit

from prospektor.core.emails import FREEMAIL_DOMAINS, email_domain, email_kind
from prospektor.core.models import Contact, Found, Lead, SiteResult
from prospektor.core.normalize import domain_of, e164

# A page listing more contacts than this is a directory of branches, not one business.
_DIRECTORY_THRESHOLD = 3
# Shorter local parts ("bay@", "kew@") are too easily something other than a place.
_MIN_PLACE_CHARS = 4


def _squash(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _belongs_to_site(found: Found, lead: Lead) -> bool:
    """Freemail, the lead's own domain, or the domain its site redirected to.

    Anything else is a third party: a web agency, a booking platform, a parent company.
    """
    domain = email_domain(found.value)
    return domain in FREEMAIL_DOMAINS or domain_of(domain) in (lead.domain, domain_of(found.page))


def _matches_branch(found: Found, lead: Lead, lead_phones: set[str]) -> bool:
    if lead.postcode and found.near_postcode == lead.postcode:
        return True
    if any(e164(phone, lead.country) in lead_phones for phone in found.near_phones):
        return True
    locality = _squash(lead.locality)
    return len(locality) >= _MIN_PLACE_CHARS and locality in _squash(found.value.partition("@")[0])


def _pick_emails(site: SiteResult, lead: Lead, lead_phones: set[str]) -> list[Found]:
    picked = [found for found in site.emails if _belongs_to_site(found, lead)]
    if len(picked) > _DIRECTORY_THRESHOLD:
        branch = [found for found in picked if _matches_branch(found, lead, lead_phones)]
        generic = [found for found in picked if email_kind(found.value) == "generic"]
        picked = branch or generic[:2]
    return picked


def _pick_phones(site: SiteResult, lead: Lead) -> dict[str, Found]:
    normalised = {}
    for found in site.phones:
        number = e164(found.value, lead.country)
        if number:
            normalised.setdefault(number, found)
    if len(normalised) > _DIRECTORY_THRESHOLD:
        normalised = {
            number: found
            for number, found in normalised.items()
            if lead.postcode and found.near_postcode == lead.postcode
        }
    return normalised


def _confirm(contact: Contact, seen: set, site: SiteResult) -> Contact:
    """A dataset value the site also shows is as fresh as the crawl; otherwise it keeps its own date."""
    if contact.value not in seen:
        return contact.model_copy(update={"confirmed": False})
    return contact.model_copy(update={"confirmed": True, "fetched": site.fetched})


def merge_site(lead: Lead, site: SiteResult) -> Lead:
    if site.status != "ok":
        return lead.model_copy(update={"crawl_status": site.status})

    seen_emails = {found.value for found in site.emails}
    seen_phones = {e164(found.value, lead.country) for found in site.phones}
    emails = [_confirm(contact, seen_emails, site) for contact in lead.emails]
    phones = [_confirm(contact, seen_phones, site) for contact in lead.phones]

    known = {contact.value for contact in emails}
    for found in _pick_emails(site, lead, {contact.value for contact in phones}):
        if found.value not in known:
            emails.append(
                Contact(
                    value=found.value,
                    source="crawl",
                    page=found.page,
                    kind=email_kind(found.value),
                    fetched=site.fetched,
                )
            )
    known = {contact.value for contact in phones}
    for number, found in _pick_phones(site, lead).items():
        if number not in known:
            phones.append(Contact(value=number, source="crawl", page=found.page, fetched=site.fetched))

    return lead.model_copy(
        update={"emails": emails, "phones": phones, "crawl_status": "ok", "site_text": site.text}
    )


def _place_named(email: str, places: dict[str, set[str]]) -> str | None:
    """The known place an address is named after: `pyrmont@`, `reception.north-sydney@`."""
    local = email.partition("@")[0]
    # The whole local part, then its dotted parts, then those split at hyphens too.
    for candidate in (_squash(local), *map(_squash, re.split(r"[._]", local)), *re.split(r"[._-]", local)):
        if len(candidate) >= _MIN_PLACE_CHARS and candidate in places:
            return candidate
    return None


def drop_sibling_branches(lead: Lead, places: dict[str, set[str]]) -> Lead:
    """Remove crawled addresses that are named after a place the lead is not in.

    places maps each squashed place name in the region to the postcodes seen there. An address named
    after a place is the lead's own when the lead's postcode is one of that place's, or the place is in
    the lead's name, locality, address or website. It is a sibling branch's, and dropped, only when the
    site also shows the naming scheme: the lead's emails name two or more places between them, or the
    address was found on a page whose URL names the same place. So a lone `miranda@` on a
    single-location site stays, whether Miranda is the suburb or the receptionist. Values from
    Overture are kept: the dataset tied them to this place.
    """
    named = {email.value: place for email in lead.emails if (place := _place_named(email.value, places))}
    if not named:
        return lead
    own_text = _squash(" ".join(filter(None, (lead.name, lead.locality, lead.address, lead.website))))
    scheme = len(set(named.values())) >= 2

    def sibling(email: Contact) -> bool:
        place = named.get(email.value)
        if not place or email.source != "crawl" or email_kind(email.value) == "generic":
            return False
        if lead.postcode in places[place] or place in own_text:
            return False
        return scheme or place in _squash(urlsplit(email.page or "").path)

    kept = [email for email in lead.emails if not sibling(email)]
    return lead if len(kept) == len(lead.emails) else lead.model_copy(update={"emails": kept})
