import csv
import json
from collections.abc import Mapping
from pathlib import Path

from prospektor.core.models import Contact, Lead

COLUMNS = [
    "name",
    "category",
    "website",
    "phones",
    "emails",
    "email_types",
    "email_mx",
    "email_verified",
    "email_sources",
    "email_fetched",
    "phone_sources",
    "phone_fetched",
    "icp_score",
    "icp_reasons",
    "outreach_angle",
    "outreach_opener",
    "address",
    "locality",
    "postcode",
    "region",
    "country",
    "lat",
    "lng",
    "socials",
    "confidence",
    "crawl_status",
    "id",
]
_PLAIN_COLUMNS = {"name", "category", "website", "address", "locality", "postcode", "region", "country",
                  "lat", "lng", "confidence", "crawl_status", "id", "icp_score", "outreach_angle",
                  "outreach_opener"}  # fmt: skip
_MX_LABELS = {True: "yes", False: "no", None: "unknown"}
# The local CSV also says which verifier answered for each address; the API's export keeps COLUMNS.
_AFTER = COLUMNS.index("email_verified") + 1
CSV_COLUMNS = [*COLUMNS[:_AFTER], "email_verified_by", *COLUMNS[_AFTER:]]


def _source(contact: Contact) -> str:
    """The page a crawled value was read on, Overture's release, or the provider that found it."""
    if contact.source == "crawl":
        return contact.page or "crawl"
    if contact.source == "overture":
        return "overture+site" if contact.confirmed else "overture"
    return contact.source


def _join(values) -> str:
    return "; ".join(values)


# Columns added per lead id after the standard ones, such as the CLI's drafted emails.
Extras = Mapping[str, Mapping[str, str]]


def _extra_names(extras: Extras) -> list[str]:
    return list(dict.fromkeys(name for columns in extras.values() for name in columns))


def write_csv(leads: list[Lead], path: Path, extras: Extras | None = None) -> None:
    extras = extras or {}
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS + _extra_names(extras))
        writer.writeheader()
        for lead in leads:
            row = lead.model_dump(include=_PLAIN_COLUMNS)
            row["phones"] = _join(phone.value for phone in lead.phones)
            row["phone_sources"] = _join(_source(phone) for phone in lead.phones)
            row["emails"] = _join(email.value for email in lead.emails)
            row["email_types"] = _join(email.kind or "other" for email in lead.emails)
            row["email_mx"] = _join(_MX_LABELS[email.mx] for email in lead.emails)
            # Blank unless the verifier was asked (--verify).
            if any(email.verification for email in lead.emails):
                row["email_verified"] = _join(email.verification or "unknown" for email in lead.emails)
                row["email_verified_by"] = _join(email.verified_by or "" for email in lead.emails)
            row["email_sources"] = _join(_source(email) for email in lead.emails)
            row["email_fetched"] = _join(email.fetched or "" for email in lead.emails)
            row["phone_fetched"] = _join(phone.fetched or "" for phone in lead.phones)
            row["socials"] = _join(lead.socials)
            row["icp_reasons"] = _join(lead.icp_reasons or [])
            writer.writerow(row | dict(extras.get(lead.id, {})))


def write_json(leads: list[Lead], path: Path, extras: Extras | None = None) -> None:
    """Full lead objects, each contact with its source, page, confirmed flag, kind, MX result, verifier result and fetched date."""
    extras = extras or {}
    rows = [lead.model_dump(mode="json") | dict(extras.get(lead.id, {})) for lead in leads]
    with path.open("w", encoding="utf-8") as handle:
        json.dump(rows, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


WRITERS = {"csv": write_csv, "json": write_json}
