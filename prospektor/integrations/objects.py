"""From a lead to the objects a target holds: one company, and contacts for usable emails.

Pure. A shared inbox becomes a contact with no name; nothing here invents one.
"""

from typing import Literal

from pydantic import BaseModel

from prospektor.core.models import Contact, Lead

ContactPolicy = Literal["role_contact", "all_emails", "company_only", "row_per_email"]
ObjectKind = Literal["company", "contact", "row"]

MAX_CONTACTS_PER_LEAD = 5
_UNUSABLE = {"invalid", "disposable"}
_BY_VERIFICATION = {"ok": 0, "catch_all": 1}
_BY_KIND = {"personal": 0, "generic": 1}


class Record(BaseModel, frozen=True):
    """One object derived from a lead. `email` is the contact's own address; a company has none."""

    object_kind: ObjectKind
    record_key: str
    object_key: str = ""
    email: Contact | None = None


def on_site(contact: Contact) -> bool:
    return contact.source == "crawl" or contact.confirmed


def usable_emails(lead: Lead) -> list[Contact]:
    """Best first: verified, then a person's over a shared inbox, then seen on the site, then first seen."""
    kept = [(index, email) for index, email in enumerate(lead.emails) if email.verification not in _UNUSABLE]
    kept.sort(
        key=lambda item: (
            _BY_VERIFICATION.get(item[1].verification or "", 2),
            _BY_KIND.get(item[1].kind or "", 2),
            not on_site(item[1]),
            item[0],
        )
    )
    return [email for _, email in kept]


def primary_email(lead: Lead) -> Contact | None:
    return next(iter(usable_emails(lead)), None)


def primary_phone(lead: Lead) -> Contact | None:
    return next((phone for phone in lead.phones if on_site(phone)), None) or next(iter(lead.phones), None)


def _by_address(emails: list[Contact]) -> list[tuple[str, Contact]]:
    """Each address once, lower-cased: the key of the object it becomes."""
    seen: dict[str, Contact] = {}
    for email in emails:
        key = email.value.strip().lower()
        if key and key not in seen:
            seen[key] = email
    return list(seen.items())


def to_records(lead: Lead, record_key: str, policy: ContactPolicy, company_kind: ObjectKind = "company") -> list[Record]:
    """The company first, then its contacts: the order a target needs to link them."""
    if policy == "row_per_email":
        # A row target for a person-shaped workflow: the lead once per usable email.
        rows = [
            Record(object_kind=company_kind, record_key=record_key, object_key=key, email=email)
            for key, email in _by_address(usable_emails(lead)[:MAX_CONTACTS_PER_LEAD])
        ]
        return rows or [Record(object_kind=company_kind, record_key=record_key)]
    records = [Record(object_kind=company_kind, record_key=record_key)]
    if policy == "company_only":
        return records
    emails = usable_emails(lead)[: 1 if policy == "role_contact" else MAX_CONTACTS_PER_LEAD]
    return records + [
        Record(object_kind="contact", record_key=record_key, object_key=key, email=email) for key, email in _by_address(emails)
    ]
