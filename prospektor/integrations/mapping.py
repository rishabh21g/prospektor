"""Field mapping: the source catalogue, the transforms, and the payload they build.

Pure. A value that is empty after its transform is left out: a push never blanks a field in the target.
"""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

import phonenumbers

from prospektor.core.models import Contact, Lead
from prospektor.integrations.objects import Record, primary_email, primary_phone
from prospektor.integrations.provider import MappingRule

JOIN = "; "
# Changes on every push, so it is no part of "did anything change".
VOLATILE_SOURCES = frozenset({"synced_at"})
# The keys a target dedupes on: a mapping that feeds one cannot be disabled.
KEY_SOURCES = frozenset({"prospektor_id", "email"})

SOURCE_FIELDS = (
    "prospektor_id", "lead_id", "search_id", "lead_url", "name", "category", "website", "domain",
    "address", "locality", "postcode", "region", "country", "full_address", "lat", "lng", "primary_phone", "phones",
    "primary_email", "emails", "email", "email_kind", "email_verification", "email_mx", "email_source",
    "phone_source", "email_fetched", "phone_fetched", "socials", "source", "confidence", "crawl_status",
    "icp_score", "icp_reasons", "outreach_angle", "outreach_opener", "synced_at",
)  # fmt: skip


# `social:<network>` picks one profile out of `socials`.
_SOCIAL_HOSTS = {"linkedin": ("linkedin.com",), "facebook": ("facebook.com", "fb.com"), "x": ("x.com", "twitter.com")}


class UnknownTransform(ValueError):
    pass


def _where(contact: Contact | None) -> str | None:
    """The page a crawled value was read on, else the name of the source that gave it."""
    if contact is None:
        return None
    return contact.page if contact.source == "crawl" and contact.page else contact.source


def full_address(lead: Lead) -> str | None:
    """The address on one line, for a target that takes it whole."""
    parts = [str(part).strip() for part in (lead.address, lead.locality, lead.region, lead.postcode, lead.country) if part]
    return ", ".join(part for part in parts if part) or None


def source_values(
    lead: Lead, record: Record, *, lead_id: str, search_id: str | None, lead_url: str | None, synced_at: datetime
) -> dict[str, Any]:
    """Every catalogue field for one record. The `email_*` fields describe the contact's own address
    on a contact and the primary address on a company."""
    email = record.email or primary_email(lead)
    phone = primary_phone(lead)
    return {
        "prospektor_id": record.record_key,
        "lead_id": lead_id,
        "search_id": search_id,
        "lead_url": lead_url,
        "full_address": full_address(lead),
        **lead.model_dump(
            include={"name", "category", "website", "domain", "address", "locality", "postcode", "region",
                     "country", "lat", "lng", "socials", "source", "confidence", "crawl_status", "icp_score",
                     "icp_reasons", "outreach_angle", "outreach_opener"}
        ),  # fmt: skip
        "primary_phone": phone.value if phone else None,
        "phones": [item.value for item in lead.phones],
        "primary_email": email.value if email else None,
        "emails": [item.value for item in lead.emails],
        "email": record.email.value if record.email else None,
        "email_kind": (email.kind or "other") if email else None,
        "email_verification": email.verification if email else None,
        "email_mx": email.mx if email else None,
        "email_source": _where(email),
        "phone_source": _where(phone),
        "email_fetched": email.fetched if email else None,
        "phone_fetched": phone.fetched if phone else None,
        "synced_at": synced_at.astimezone(UTC).isoformat(timespec="seconds"),
    }


def _first(value: Any) -> Any:
    return (value[0] if value else None) if isinstance(value, list) else value


def _moment(value: Any) -> datetime | None:
    text = str(_first(value) or "")
    try:
        parsed = datetime.fromisoformat(text) if "T" in text else datetime.combine(date.fromisoformat(text), datetime.min.time())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso_date(value: Any) -> str | None:
    moment = _moment(value)
    return moment.date().isoformat() if moment else None


def _epoch_ms(value: Any) -> int | None:
    moment = _moment(value)
    return int(moment.timestamp() * 1000) if moment else None


def _e164(value: Any) -> str | None:
    text = str(_first(value) or "")
    try:
        number = phonenumbers.parse(text, None)
    except phonenumbers.NumberParseException:
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def _yes_no(value: Any) -> str | None:
    return None if value is None else ("yes" if value else "no")


_TRANSFORMS: dict[str, Callable[[Any], Any]] = {
    "none": lambda value: value,
    "join_semicolon": lambda value: JOIN.join(str(item) for item in value) if isinstance(value, list) else value,
    "first": _first,
    "lowercase": lambda value: str(_first(value)).lower() if _first(value) is not None else None,
    "e164": _e164,
    "bool_yes_no": _yes_no,
    "iso_date": _iso_date,
    "epoch_ms": _epoch_ms,
}


def _social(network: str, value: Any) -> str | None:
    """The first profile on that network among a lead's social links."""
    if network not in _SOCIAL_HOSTS:
        raise UnknownTransform(f"social:{network}")
    links = value if isinstance(value, list) else [value] if value else []
    for link in links:
        host = (urlsplit(str(link) if "://" in str(link) else f"https://{link}").hostname or "").removeprefix("www.")
        if any(host == known or host.endswith(f".{known}") for known in _SOCIAL_HOSTS[network]):
            return str(link)
    return None


def transform(name: str, value: Any) -> Any:
    if name.startswith("social:"):
        return _social(name.partition(":")[2], value)
    if name.startswith("truncate:"):
        text = _TRANSFORMS["join_semicolon"](value)
        return None if text is None else str(text)[: int(name.partition(":")[2])]
    if name not in _TRANSFORMS:
        raise UnknownTransform(name)
    return _TRANSFORMS[name](value)


def _mapped(rule: MappingRule, values: dict[str, Any]) -> Any:
    if rule.source_field is None:
        return rule.constant_value
    value = transform(rule.transform, values.get(rule.source_field))
    # A list no transform flattened is sent the way the CSV export writes it.
    return JOIN.join(str(item) for item in value) if isinstance(value, list) else value


def _is_empty(value: Any) -> bool:
    return value is None or value == ""


def build_payload(
    rules: list[MappingRule], record: Record, values: dict[str, Any], *, first_push: bool, own_only: bool = False
) -> dict[str, Any]:
    """What to send for one record. `first_push_only` fields go once; `own_only` keeps to the fields
    Prospektor created, for a record it did not create."""
    payload: dict[str, Any] = {}
    for rule in rules:
        if not rule.enabled or rule.object_kind != record.object_kind:
            continue
        key = rule.source_field in KEY_SOURCES
        if rule.write_policy == "first_push_only" and not first_push and not key:
            continue
        if own_only and not rule.create_in_target and not key:
            continue
        value = _mapped(rule, values)
        if not _is_empty(value):
            payload[rule.target_field] = value
    return payload


def payload_hash(rules: list[MappingRule], record: Record, values: dict[str, Any]) -> bytes:
    """SHA-256 of what a re-push would send: equal hashes mean there is nothing to write."""
    lasting = [rule for rule in rules if rule.source_field not in VOLATILE_SOURCES]
    payload = build_payload(lasting, record, values, first_push=False)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()).digest()


class InvalidMapping(ValueError):
    pass


def check(rules: list[MappingRule]) -> None:
    """The rules a saved mapping must meet."""
    seen: set[tuple[str, str]] = set()
    for rule in rules:
        if (rule.source_field is None) == (rule.constant_value is None):
            raise InvalidMapping(f"{rule.target_field}: give a source field or a constant, not both and not neither.")
        if rule.source_field is not None and rule.source_field not in SOURCE_FIELDS:
            raise InvalidMapping(f"{rule.target_field}: {rule.source_field!r} is not a Prospektor field.")
        try:
            transform(rule.transform, None)
        except (UnknownTransform, ValueError):
            raise InvalidMapping(f"{rule.target_field}: {rule.transform!r} is not a transform.") from None
        if (rule.object_kind, rule.target_field) in seen:
            raise InvalidMapping(f"{rule.target_field} is mapped twice for a {rule.object_kind}.")
        seen.add((rule.object_kind, rule.target_field))
        if rule.source_field in KEY_SOURCES and rule.target_field == rule.source_field and not rule.enabled:
            raise InvalidMapping(f"{rule.target_field} is how records are matched; it cannot be switched off.")
