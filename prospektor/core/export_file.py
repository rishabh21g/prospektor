"""The export file: the CLI's CSV columns plus provenance, or one JSON object per line. Pure.

Every text cell of the CSV is made safe for a spreadsheet: a business named `=HYPERLINK(...)` must
not run when a customer opens the file.
"""

import csv
import io
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from prospektor.core.export import COLUMNS as V1_COLUMNS
from prospektor.core.models import MailProfile

FORMATS = ("csv", "jsonl")
MAIL_COLUMNS = ["mail_provider", "mail_spf", "mail_dmarc", "mail_sender"]
COLUMNS = [*V1_COLUMNS, "sources", "data_tags", *MAIL_COLUMNS]
SITE_CRAWL = "site_crawl"
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
_PLAIN = (
    "name", "category", "website", "address", "locality", "postcode", "region", "country", "lat", "lng",
    "confidence", "crawl_status", "id", "icp_score", "outreach_angle", "outreach_opener",
)  # fmt: skip
_MX_LABELS = {True: "yes", False: "no", None: "unknown"}


class ExportContact(BaseModel):
    """One observation of a value, as the API's `Contact`."""

    value: str
    source: str
    page: str | None = None
    confirmed: bool = False
    kind: str | None = None
    mx: bool | None = None
    verification: str | None = None
    fetched_at: datetime
    key_owner: str = "platform"
    verified_at: datetime | None = None
    # The org-scoped source without which this row would not exist; not part of the file.
    via_source: str | None = Field(default=None, exclude=True)


class ExportSource(BaseModel):
    source: str
    source_id: str | None = None
    fetched_at: datetime
    key_owner: str = Field(default="platform", exclude=True)


class ExportLead(BaseModel):
    id: str
    search_id: str
    place_key: str
    name: str
    category: str | None = None
    address: str | None = None
    locality: str | None = None
    postcode: str | None = None
    region: str | None = None
    country: str | None = None
    lat: float
    lng: float
    website: str | None = None
    domain: str | None = None
    phones: list[ExportContact] = []
    emails: list[ExportContact] = []
    socials: list[str] = []
    confidence: float = 0.0
    sources: list[ExportSource] = []
    data_tags: list[str] = []
    crawl_status: str | None = None
    icp_score: int | None = None
    icp_reasons: list[str] | None = None
    icp_signals: dict[str, Any] | None = None
    mail: MailProfile | None = None
    outreach_angle: str | None = None
    outreach_opener: str | None = None
    created_at: datetime
    core_source: str = Field(default="", exclude=True)


def neutralise(cell: Any) -> Any:
    """Prefix a text cell a spreadsheet would run as a formula with a single quote. Numbers pass as they are."""
    if isinstance(cell, str) and cell.startswith(_FORMULA_STARTS):
        return "'" + cell
    return cell


def unknown_columns(columns: Sequence[str]) -> list[str]:
    return [column for column in columns if column not in COLUMNS]


def without_sources(lead: ExportLead, excluded: frozenset[str]) -> ExportLead | None:
    """The lead without what the excluded sources supplied; None when its core fields came from one."""
    if not excluded:
        return lead
    if lead.core_source in excluded:
        return None

    def kept(contacts: list[ExportContact]) -> list[ExportContact]:
        return [c for c in contacts if c.source not in excluded and c.via_source not in excluded]

    sources = [source for source in lead.sources if source.source not in excluded]
    return lead.model_copy(
        update={
            "phones": kept(lead.phones),
            "emails": kept(lead.emails),
            "sources": sources,
            "data_tags": [tag for tag in lead.data_tags if tag not in excluded],
        }
    )


def _by_value(contacts: Iterable[ExportContact]) -> dict[str, list[ExportContact]]:
    """A value several sources supplied is one cell entry; first seen keeps its place."""
    grouped: dict[str, list[ExportContact]] = {}
    for contact in contacts:
        grouped.setdefault(contact.value, []).append(contact)
    return grouped


def _origin(observations: list[ExportContact]) -> str:
    """Where a value came from: each source, the page for a crawled value, `site` when the site confirmed it."""
    labels = [(o.page or SITE_CRAWL) if o.source == SITE_CRAWL else o.source for o in observations]
    if any(o.confirmed for o in observations) and not any(o.source == SITE_CRAWL for o in observations):
        labels.append("site")
    return "+".join(dict.fromkeys(labels))


def _fetched(observations: list[ExportContact]) -> str:
    return max(o.fetched_at for o in observations).astimezone(UTC).date().isoformat()


def _first(observations: list[ExportContact], field: str) -> Any:
    return next((getattr(o, field) for o in observations if getattr(o, field) is not None), None)


def _join(values: Iterable[str]) -> str:
    return "; ".join(values)


def mail_cells(mail: MailProfile | None) -> dict[str, Any]:
    """The four `mail_*` cells. Blank when the domain's mail was not looked up; "none" is a domain that takes no mail."""
    if mail is None:
        return dict.fromkeys(MAIL_COLUMNS)
    return {
        "mail_provider": mail.provider_name or mail.provider,
        "mail_spf": _MX_LABELS[mail.spf],
        "mail_dmarc": mail.dmarc or "not published",
        "mail_sender": mail.sender,
    }


def csv_row(lead: ExportLead) -> dict[str, Any]:
    """The CLI's row (`core/export.py`) from v2's per-source contacts, plus `sources` and `data_tags`."""
    phones, emails = _by_value(lead.phones), _by_value(lead.emails)
    row: dict[str, Any] = {name: getattr(lead, name) for name in _PLAIN}
    row["phones"] = _join(phones)
    row["phone_sources"] = _join(_origin(seen) for seen in phones.values())
    row["phone_fetched"] = _join(_fetched(seen) for seen in phones.values())
    row["emails"] = _join(emails)
    row["email_types"] = _join(_first(seen, "kind") or "other" for seen in emails.values())
    row["email_mx"] = _join(_MX_LABELS[_first(seen, "mx")] for seen in emails.values())
    answers = [_first(seen, "verification") for seen in emails.values()]
    # Blank unless the verifier was asked, as in the CLI's export.
    row["email_verified"] = _join(answer or "unknown" for answer in answers) if any(answers) else None
    row["email_sources"] = _join(_origin(seen) for seen in emails.values())
    row["email_fetched"] = _join(_fetched(seen) for seen in emails.values())
    row["socials"] = _join(lead.socials)
    row["icp_reasons"] = _join(lead.icp_reasons or [])
    row["sources"] = _join(dict.fromkeys(source.source for source in lead.sources))
    row["data_tags"] = _join(lead.data_tags)
    return row | mail_cells(lead.mail)


def _csv_lines(rows: Iterable[Sequence[Any]]) -> bytes:
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerows([neutralise(cell) for cell in row] for row in rows)
    return buffer.getvalue().encode("utf-8")


def header(file_format: str, columns: Sequence[str] | None) -> bytes:
    return _csv_lines([list(columns or COLUMNS)]) if file_format == "csv" else b""


def encode(leads: Iterable[ExportLead], file_format: str, columns: Sequence[str] | None) -> bytes:
    """The bytes of these leads' lines in the file."""
    if file_format == "csv":
        names = list(columns or COLUMNS)
        return _csv_lines([row[name] for name in names] for row in map(csv_row, leads))
    return b"".join(lead.model_dump_json().encode("utf-8") + b"\n" for lead in leads)
