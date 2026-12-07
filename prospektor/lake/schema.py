"""The lake's physical schema: PlaceRecord flattened, plus the helper columns searches filter on."""

import math
import struct
from datetime import date
from typing import Any

from prospektor.core.normalize import domain_of
from prospektor.sources.record import Address, ContactValue, LegalEntity, PlaceRecord

SCHEMA_VERSION = 1

_VALUES = "STRUCT(\"value\" VARCHAR, upstream VARCHAR, kind VARCHAR, page_url VARCHAR)[]"
_LEGAL = (
    "STRUCT(scheme VARCHAR, id VARCHAR, legal_name VARCHAR, legal_form VARCHAR, status VARCHAR, "
    "registered_on DATE, industry_codes VARCHAR[], parent_id VARCHAR)"
)

# Column name -> DuckDB type, in file order. `geometry` is staged as hex and stored as WKB.
COLUMNS: dict[str, str] = {
    "source": "VARCHAR",
    "source_record_id": "VARCHAR",
    "release": "VARCHAR",
    "fetched_at": "DATE",
    "record_kind": "VARCHAR",
    "name": "VARCHAR",
    "alt_names": "VARCHAR[]",
    "brand": "VARCHAR",
    "brand_wikidata": "VARCHAR",
    "branch": "VARCHAR",
    "source_categories": "VARCHAR[]",
    "category_ids": "VARCHAR[]",
    "address_freeform": "VARCHAR",
    "street": "VARCHAR",
    "house_number": "VARCHAR",
    "locality": "VARCHAR",
    "region": "VARCHAR",
    "postcode": "VARCHAR",
    "country": "VARCHAR",
    "lat": "DOUBLE",
    "lng": "DOUBLE",
    "geo_precision": "VARCHAR",
    "geometry": "BLOB",
    "websites": _VALUES,
    "phones": _VALUES,
    "emails": _VALUES,
    "socials": "VARCHAR[]",
    "operating_status": "VARCHAR",
    "closed_on": "DATE",
    "source_updated_on": "DATE",
    "source_confidence": "DOUBLE",
    "legal": _LEGAL,
    "upstreams": "VARCHAR[]",
    "source_dataset": "VARCHAR",
    "source_ref": "VARCHAR",
    "domain": "VARCHAR",
    "phone_values": "VARCHAR[]",
    "cell_row": "INTEGER",
    "cell_col": "INTEGER",
    "zkey": "UINTEGER",
}
# What a search reads back: everything a PlaceRecord is rebuilt from.
RECORD_COLUMNS = [name for name in COLUMNS if name not in ("geometry", "domain", "phone_values", "zkey")]

GEO_METADATA = (
    '{"version":"1.0.0","primary_column":"geometry",'
    '"columns":{"geometry":{"encoding":"WKB","geometry_types":["Point"]}}}'
)

# The local pipeline's dedupe grid: cells at least 250 m wide (prospektor/core/dedupe.py).
CELL_DEG = 0.25 / 111.0


def cell_width_deg(row: int) -> float:
    """Longitude width of the cells in one latitude row, so a cell is about 250 m wide at any latitude."""
    middle = (row + 0.5) * CELL_DEG
    return CELL_DEG / max(math.cos(math.radians(middle)), 0.1)


def cell_of(lat: float, lng: float) -> tuple[int, int]:
    row = math.floor(lat / CELL_DEG)
    return row, math.floor(lng / cell_width_deg(row))


def cells_near(lat: float, lng: float) -> set[tuple[int, int]]:
    """Every cell that can hold a point within one cell width of this one."""
    row = math.floor(lat / CELL_DEG)
    near = set()
    for other in (row - 1, row, row + 1):
        width = cell_width_deg(other)
        first, last = math.floor((lng - width) / width), math.floor((lng + width) / width)
        near.update((other, col) for col in range(first, last + 1))
    return near


def zkey(lat: float, lng: float) -> int:
    """Longitude and latitude quantised to 16 bits each, bits interleaved: near on the ground, near in the file."""
    x = min(65535, max(0, int((lng + 180.0) / 360.0 * 65536)))
    y = min(65535, max(0, int((lat + 90.0) / 180.0 * 65536)))
    key = 0
    for bit in range(16):
        key |= ((x >> bit) & 1) << (2 * bit) | ((y >> bit) & 1) << (2 * bit + 1)
    return key


def _wkb_point_hex(lat: float, lng: float) -> str:
    return struct.pack("<BIdd", 1, 1, lng, lat).hex()


def _values(values: list[ContactValue]) -> list[dict[str, Any]]:
    return [
        {"value": v.value, "upstream": v.upstream, "kind": v.kind, "page_url": v.page_url} for v in values
    ]


def to_row(record: PlaceRecord) -> dict[str, Any]:
    """One JSON-ready lake row. A value's `source` and `fetched_at` are the row's, so they are not repeated."""
    located = record.lat is not None and record.lng is not None
    row, col = cell_of(record.lat, record.lng) if located else (None, None)
    address = record.address
    return {
        "source": record.source,
        "source_record_id": record.source_record_id,
        "release": record.release,
        "fetched_at": record.fetched_at.isoformat(),
        "record_kind": record.record_kind,
        "name": record.name,
        "alt_names": record.alt_names,
        "brand": record.brand,
        "brand_wikidata": record.brand_wikidata,
        "branch": record.branch,
        "source_categories": record.source_categories,
        "category_ids": record.category_ids,
        "address_freeform": address.freeform,
        "street": address.street,
        "house_number": address.house_number,
        "locality": address.locality,
        "region": address.region,
        "postcode": address.postcode,
        "country": address.country,
        "lat": record.lat,
        "lng": record.lng,
        "geo_precision": record.geo_precision,
        "geometry": _wkb_point_hex(record.lat, record.lng) if located else None,
        "websites": _values(record.websites),
        "phones": _values(record.phones),
        "emails": _values(record.emails),
        "socials": record.socials,
        "operating_status": record.operating_status,
        "closed_on": record.closed_on.isoformat() if record.closed_on else None,
        "source_updated_on": record.source_updated_on.isoformat() if record.source_updated_on else None,
        "source_confidence": record.source_confidence,
        "legal": record.legal.model_dump(mode="json") if record.legal else None,
        "upstreams": record.upstreams,
        "source_dataset": record.source_dataset,
        "source_ref": record.source_ref,
        "domain": next((d for d in (domain_of(site.value) for site in record.websites) if d), None),
        "phone_values": [phone.value for phone in record.phones],
        "cell_row": row,
        "cell_col": col,
        "zkey": zkey(record.lat, record.lng) if located else None,
    }


def from_row(row: dict[str, Any]) -> PlaceRecord:
    """A lake row back as the record it was written from. Everything in the lake is shared-scope."""
    source, fetched_at = row["source"], row["fetched_at"]

    def values(items: list[dict[str, Any]] | None) -> list[ContactValue]:
        return [ContactValue(source=source, fetched_at=fetched_at, **item) for item in items or []]

    return PlaceRecord(
        source=source,
        source_record_id=row["source_record_id"],
        release=row["release"],
        fetched_at=fetched_at,
        record_kind=row["record_kind"],
        name=row["name"],
        alt_names=row["alt_names"] or [],
        brand=row["brand"],
        brand_wikidata=row["brand_wikidata"],
        branch=row["branch"],
        source_categories=row["source_categories"] or [],
        category_ids=row["category_ids"] or [],
        address=Address(
            freeform=row["address_freeform"],
            street=row["street"],
            house_number=row["house_number"],
            locality=row["locality"],
            region=row["region"],
            postcode=row["postcode"],
            country=row["country"],
        ),
        lat=row["lat"],
        lng=row["lng"],
        geo_precision=row["geo_precision"],
        websites=values(row["websites"]),
        phones=values(row["phones"]),
        emails=values(row["emails"]),
        socials=row["socials"] or [],
        operating_status=row["operating_status"],
        closed_on=row["closed_on"],
        source_updated_on=row["source_updated_on"],
        source_confidence=row["source_confidence"],
        legal=LegalEntity(**row["legal"]) if row["legal"] and row["legal"].get("id") else None,
        upstreams=row["upstreams"] or [],
        source_dataset=row["source_dataset"],
        source_ref=row["source_ref"],
        data_scope="shared",
    )


def release_date(release: str) -> date:
    """Releases are named by date (`2026-09-23.1`, `2026-09-15`); the date is what a value's `fetched_at` is."""
    return date.fromisoformat(release[:10])
