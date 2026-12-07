"""A Places API (New) place as a `PlaceRecord`. Pure."""

from datetime import date
from typing import Any

from prospektor.sources.bulk import normalise
from prospektor.sources.record import Address, PlaceRecord
from prospektor.taxonomy.mapping import SourceMapping

SOURCE = "google_places"

_STATUS = {
    "OPERATIONAL": "open",
    "CLOSED_TEMPORARILY": "temporarily_closed",
    "CLOSED_PERMANENTLY": "permanently_closed",
}
# addressComponents type -> Address field; the first component of a type wins.
_PARTS = (
    ("locality", "locality"),
    ("postal_town", "locality"),
    ("administrative_area_level_1", "region"),
    ("postal_code", "postcode"),
    ("route", "street"),
    ("street_number", "house_number"),
)


def _components(place: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for component in place.get("addressComponents") or []:
        for kind in component.get("types") or []:
            found.setdefault(kind, component)
    return found


def _address(place: dict[str, Any], fallback_country: str | None) -> Address | None:
    """None when the place names no country and the search covers more than one: `e164` needs it."""
    parts = _components(place)
    country = (parts.get("country") or {}).get("shortText") or fallback_country
    if not country:
        return None
    fields = {}
    for kind, name in _PARTS:
        if kind in parts and name not in fields:
            fields[name] = parts[kind].get("longText") or parts[kind].get("shortText")
    return Address(freeform=place.get("formattedAddress"), country=country.upper(), **fields)


def to_record(
    place: dict[str, Any],
    *,
    fetched_at: date,
    mapping: SourceMapping,
    asked_category: str,
    fallback_country: str | None = None,
) -> PlaceRecord | None:
    """None for a place that cannot be a lead: no id, no name, no coordinates or no country.

    Every value is tagged `google_places`, and the record is org-scoped: it may be stored for the
    org whose key fetched it and nowhere else.
    """
    place_id = place.get("id")
    name = (place.get("displayName") or {}).get("text")
    location = place.get("location") or {}
    address = _address(place, fallback_country)
    if not (place_id and name and address) or "latitude" not in location or "longitude" not in location:
        return None
    types = list(dict.fromkeys(filter(None, [place.get("primaryType"), *(place.get("types") or [])])))
    category_ids = mapping.canonical(types)
    # The place answered a query for this category, whatever its own types map to.
    if asked_category not in category_ids:
        category_ids = [*category_ids, asked_category]
    return PlaceRecord(
        source=SOURCE,
        source_record_id=place_id,
        fetched_at=fetched_at,
        name=name,
        source_categories=types,
        category_ids=category_ids,
        address=address,
        lat=location["latitude"],
        lng=location["longitude"],
        geo_precision="point",
        websites=normalise.websites([place.get("websiteUri")], SOURCE, fetched_at),
        phones=normalise.phones([place.get("internationalPhoneNumber")], address.country, SOURCE, fetched_at),
        operating_status=_STATUS.get(place.get("businessStatus") or "", "unknown"),
        data_scope="org",
    )
