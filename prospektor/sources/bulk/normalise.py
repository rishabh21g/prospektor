"""Value clean-up shared by the bulk connectors: the local pipeline's helpers, applied the way `to_lead` applies them."""

from collections.abc import Iterable
from datetime import date

from prospektor.core.emails import clean_email, email_kind
from prospektor.core.normalize import clean_url, e164, unique
from prospektor.sources.record import ContactValue


def split_values(raw: str | None) -> list[str]:
    """`a;b` to its parts: how OSM-style sources write several values in one property."""
    return [part.strip() for part in (raw or "").split(";") if part.strip()]


def contact_values(
    values: Iterable[str | None], source: str, fetched_at: date, *, upstream: str | None = None, page_url: str | None = None
) -> list[ContactValue]:
    return [
        ContactValue(value=value, source=source, fetched_at=fetched_at, upstream=upstream, page_url=page_url)
        for value in unique(values)
    ]


def websites(raw: Iterable[str | None], source: str, fetched_at: date, **provenance) -> list[ContactValue]:
    return contact_values((clean_url(url) for url in raw), source, fetched_at, **provenance)


def phones(raw: Iterable[str | None], country: str, source: str, fetched_at: date, **provenance) -> list[ContactValue]:
    """E.164 numbers; one that is not valid for the country is dropped, as in the local pipeline."""
    return contact_values((e164(phone, country) for phone in raw), source, fetched_at, **provenance)


def emails(raw: Iterable[str | None], source: str, fetched_at: date, **provenance) -> list[ContactValue]:
    cleaned = contact_values((clean_email(email) for email in raw if email), source, fetched_at, **provenance)
    return [value.model_copy(update={"kind": email_kind(value.value)}) for value in cleaned]


def parse_date(raw: object) -> date | None:
    """The date at the start of an ISO date or timestamp, or None."""
    if isinstance(raw, date):
        return raw if type(raw) is date else raw.date()  # a datetime is a date too
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None
