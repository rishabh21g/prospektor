"""`GET /searches/{id}/export.csv` : the CLI's columns plus `sources`, `data_tags` and the mail columns, streamed."""

import csv
import io
from collections.abc import AsyncIterator, Iterable

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.export import COLUMNS as V1_COLUMNS
from prospektor.core.export_file import MAIL_COLUMNS, mail_cells
from prospektor.interfaces.api_v2.lead_listing import shape
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.schemas.leads import Contact, Lead
from prospektor.interfaces.api_v2.transactions import org_transaction
from prospektor.storage import lead_reads
from prospektor.storage.lead_reads import LeadFilter, LeadSort

COLUMNS = [*V1_COLUMNS, "sources", "data_tags", *MAIL_COLUMNS]
BATCH = 1000
_FORMULA_STARTS = ("=", "+", "-", "@")
_MX = {True: "yes", False: "no", None: "unknown"}
_PLAIN = ("name", "category", "website", "address", "locality", "postcode", "region", "country", "lat", "lng",
          "confidence", "crawl_status", "id", "icp_score", "outreach_angle", "outreach_opener")  # fmt: skip


def safe_cell(value: object) -> object:
    """A text cell a spreadsheet would run as a formula is prefixed with `'`."""
    if isinstance(value, str) and value.startswith(_FORMULA_STARTS):
        return "'" + value
    return value


def _join(values: Iterable[str]) -> str:
    return "; ".join(values)


def _origin(contact: Contact) -> str:
    if contact.source == "site_crawl":
        return contact.page or contact.source
    return f"{contact.source}+site" if contact.confirmed else contact.source


def _day(contact: Contact) -> str:
    return contact.fetched_at.date().isoformat() if contact.fetched_at else ""


def row_of(lead: Lead) -> dict[str, object]:
    row: dict[str, object] = {name: getattr(lead, name) for name in _PLAIN}
    row |= {
        "phones": _join(phone.value for phone in lead.phones),
        "phone_sources": _join(_origin(phone) for phone in lead.phones),
        "phone_fetched": _join(_day(phone) for phone in lead.phones),
        "emails": _join(email.value for email in lead.emails),
        "email_types": _join(email.kind or "other" for email in lead.emails),
        "email_mx": _join(_MX[email.mx] for email in lead.emails),
        "email_sources": _join(_origin(email) for email in lead.emails),
        "email_fetched": _join(_day(email) for email in lead.emails),
        "socials": _join(lead.socials),
        "icp_reasons": _join(lead.icp_reasons or []),
        "sources": _join(source.source for source in lead.sources),
        "data_tags": _join(lead.data_tags),
        **mail_cells(lead.mail),
    }
    # Blank unless the verifier was asked.
    if any(email.verification for email in lead.emails):
        row["email_verified"] = _join(email.verification or "unknown" for email in lead.emails)
    return {name: safe_cell(value) for name, value in row.items()}


def encode(rows: Iterable[dict[str, object]], *, header: bool = False) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS)
    if header:
        writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


async def matching(session: AsyncSession, org_id: str, wanted: LeadFilter, search: Row) -> int:
    return await lead_reads.count(session, org_id, wanted, lead_reads.search_id_range(search.created_at))


async def lines(
    resources: Resources, org_id: str, wanted: LeadFilter, sort: LeadSort, search: Row
) -> AsyncIterator[str]:
    """The header, then a batch at a time by keyset; each batch in a short transaction of its own.

    The request's own session has ended by the time the body is sent, and no connection is held
    while the client reads.
    """
    yield encode([], header=True)
    id_range = lead_reads.search_id_range(search.created_at)
    after = None
    while True:
        async with org_transaction(resources, org_id) as session:
            rows = await lead_reads.page(session, org_id, wanted, sort, limit=BATCH, after=after, id_range=id_range)
            leads = await shape(session, org_id, rows)
        if leads:
            yield encode(row_of(lead) for lead in leads)
        if len(rows) < BATCH:
            return
        after = (rows[-1].sort_key, rows[-1].id)
