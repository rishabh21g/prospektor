"""The single-record lookup's answer, built from one `site_cache` row. Pure.

As built the lookup knows a business by its site alone: the places lake is not read, so `company`
carries the domain and the website and nothing else.
"""

import hashlib
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from prospektor.core.emails import email_kind
from prospektor.core.normalize import clean_url, domain_of, e164
from prospektor.interfaces.api_v2.schemas.enrich import EnrichCompany, EnrichRequest, EnrichResult, EnrichSource
from prospektor.interfaces.api_v2.schemas.leads import Contact

SITE_CRAWL = "site_crawl"
# A person's address before a shared inbox, as a push orders them.
_BY_KIND = {"personal": 0, "generic": 1}


class NoSite(ValueError):
    """The request names no site a crawl could read. `field` is the one to blame."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def site_of(asked: EnrichRequest) -> str:
    """The registered domain the request names. Raises NoSite."""
    named = {field: domain_of(value) for field in ("domain", "website") if (value := getattr(asked, field))}
    if not named:
        raise NoSite("domain", "give `domain` or `website`")
    for field, domain in named.items():
        if domain is None:
            raise NoSite(field, "not a business's own site: a shared host, an address or not a domain")
    if len(set(named.values())) > 1:
        raise NoSite("website", "is on a different domain from `domain`")
    return next(iter(named.values()))  # type: ignore[return-value]


def request_id(domain: str) -> str:
    """The same for every lookup of a domain, so repeats wait for one crawl and not one each."""
    return hashlib.sha256(domain.encode()).hexdigest()[:24]


def not_found(domain: str | None = None) -> EnrichResult:
    return EnrichResult(
        status="not_found", matched=False, company=EnrichCompany(domain=domain), emails=[], phones=[], best_email=None,
        best_phone=None, crawl_status=None, sources=[], credits_charged=0, cached=False,
    )  # fmt: skip


def _emails(found: Sequence[dict[str, Any]], fetched_at: datetime, keep: Callable[[str], bool], personal: bool) -> list[Contact]:
    seen: dict[str, Contact] = {}
    for item in found:
        value = str(item.get("value") or "").strip().lower()
        kind = email_kind(value) if value else None
        if not value or value in seen or not keep(value) or (kind == "personal" and not personal):
            continue
        seen[value] = Contact(value=value, source=SITE_CRAWL, page=item.get("page"), kind=kind, fetched_at=fetched_at)
    return sorted(seen.values(), key=lambda contact: _BY_KIND.get(contact.kind or "", 2))


def _phones(found: Sequence[dict[str, Any]], fetched_at: datetime, country: str | None) -> list[Contact]:
    seen: dict[str, Contact] = {}
    for item in found:
        raw = str(item.get("value") or "").strip()
        value = e164(raw, country) or raw
        if value and value not in seen:
            seen[value] = Contact(value=value, source=SITE_CRAWL, page=item.get("page"), fetched_at=fetched_at)
    return list(seen.values())


def result_of(
    row: Any, domain: str, asked: EnrichRequest, *, keep_email: Callable[[str], bool], cached: bool, credits_charged: int = 0
) -> EnrichResult:
    """The answer for a crawled site. `keep_email` is false for an address on a suppression list.
    A site that refused the crawl, or whose robots.txt did, is `blocked`."""
    country = asked.country.upper() if asked.country else None
    emails = _emails(row.emails or (), row.fetched_at, keep_email, asked.include_personal)
    phones = _phones(row.phones or (), row.fetched_at, country)
    return EnrichResult(
        status="ok" if row.status == "ok" else "blocked",
        matched=True,
        company=EnrichCompany(domain=domain, website=row.final_url or clean_url(row.url_key)),
        emails=emails,
        phones=phones,
        best_email=emails[0].value if emails else None,
        best_phone=phones[0].value if phones else None,
        crawl_status=row.status,
        sources=[EnrichSource(source=SITE_CRAWL, fetched_at=row.fetched_at)],
        credits_charged=credits_charged,
        cached=cached,
    )
