"""Synthetic places for the lake, connector and resolution tests. Nothing here touches the network."""

import json
import threading
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import duckdb

from prospektor.core.models import BBox
from prospektor.discovery import overture
from prospektor.lake.ingest import ingest_release
from prospektor.lake.layout import Lake
from prospektor.sources.base import Country, Dropped, ExtractStats, Release, Scope, standard_reasons
from prospektor.sources.bulk import normalise
from prospektor.sources.record import Address, PlaceRecord
from prospektor.sources.spec import Capability, CredentialSpec, Licence, SourceSpec

RELEASE = "2026-09-23.1"
SYDNEY = BBox(west=151.0, south=-34.0, east=151.4, north=-33.7)
# Three countries: Sydney, Auckland, London.
CENTRES = {"AU": (-33.87, 151.21), "NZ": (-36.85, 174.76), "GB": (51.51, -0.13)}
DIALS = {"AU": "+6129000", "NZ": "+649300", "GB": "+44207946"}
LICENCE = Licence(name="test", url="https://example.test/licence")


def record(
    source: str,
    record_id: str,
    name: str,
    *,
    country: str = "AU",
    lat: float | None = -33.87,
    lng: float | None = 151.21,
    phones: tuple[str, ...] = (),
    websites: tuple[str, ...] = (),
    emails: tuple[str, ...] = (),
    categories: tuple[str, ...] = ("health_care", "outpatient_care_facility", "dental_clinic"),
    confidence: float | None = 0.9,
    release: str = RELEASE,
    postcode: str | None = "2000",
    **fields,
) -> PlaceRecord:
    fetched = date.fromisoformat(release[:10])
    located = lat is not None and lng is not None
    return PlaceRecord(
        source=source,
        source_record_id=record_id,
        release=release,
        fetched_at=fetched,
        name=name,
        source_categories=list(categories),
        category_ids=list(categories),
        address=Address(freeform="1 Test St", locality="Testville", postcode=postcode, country=country),
        lat=lat,
        lng=lng,
        geo_precision=fields.pop("geo_precision", "point" if located else "none"),
        websites=normalise.websites(websites, source, fetched),
        phones=normalise.contact_values(phones, source, fetched),
        emails=normalise.emails(emails, source, fetched),
        source_confidence=confidence,
        data_scope=fields.pop("data_scope", "shared"),
        **fields,
    )


def spec(name: str, **fields) -> SourceSpec:
    return SourceSpec(
        name=name,
        kind="bulk",
        capabilities=frozenset({Capability.DISCOVER}),
        licence=LICENCE,
        data_scope=fields.pop("data_scope", "shared"),
        credential=fields.pop("credential", CredentialSpec()),
        **fields,
    )


class FakeBulkConnector:
    """A bulk source that holds its records in memory and counts how often each country is read."""

    def __init__(self, name: str, records: list[PlaceRecord], releases: tuple[str, ...] = (RELEASE,), **spec_fields):
        self.spec = spec(name, **spec_fields)
        self._records = records
        self._releases = releases
        self.reads: list[str] = []
        self._guard = threading.Lock()
        self.problems: list[str] = []
        # Set by a test to hold every read until it is released: forces two ingests to overlap.
        self.gate: threading.Event | None = None

    def release(self, release_id: str) -> Release:
        return Release(id=release_id, published_on=date.fromisoformat(release_id[:10]), location=f"mem://{release_id}")

    def list_releases(self) -> list[Release]:
        return [self.release(name) for name in self._releases]

    def records(self, release: Release, scope: Scope, work_dir: Path, dropped: Dropped) -> Iterator[PlaceRecord]:
        with self._guard:
            self.reads.append(scope.code if isinstance(scope, Country) else "bbox")
        if self.gate is not None:
            self.gate.wait(5)
        for item in self._records:
            if item.release not in (None, release.id):
                continue
            if isinstance(scope, Country):
                inside = item.address.country == scope.code
            else:
                inside = item.lat is not None and (
                    scope.west <= item.lng <= scope.east and scope.south <= item.lat <= scope.north
                )
            if inside:
                yield item

    def validate(self, stats: ExtractStats, previous: ExtractStats | None) -> list[str]:
        return [*self.problems, *standard_reasons(stats, previous)]


def town(source: str, country: str, count: int, *, release: str = RELEASE, start: int = 0) -> list[PlaceRecord]:
    """`count` distinct dentists scattered about 300 m apart around the country's centre."""
    lat, lng = CENTRES[country]
    return [
        record(
            source,
            f"{source}-{country}-{n:04d}",
            f"{country} Dental {n:04d}",
            country=country,
            lat=round(lat + 0.003 * (n % 40), 6),
            lng=round(lng + 0.004 * (n // 40), 6),
            phones=(f"{DIALS[country]}{n:04d}",),
            websites=(f"http://{source}-{country.lower()}-{n}.com",),
            release=release,
        )
        for n in range(start, start + count)
    ]


def fixture_lake(root: Path, per_country: int = 30) -> tuple[Lake, dict[str, FakeBulkConnector]]:
    """A lake on local disk: three countries, two sources, one usable release each."""
    lake = Lake(root)
    connectors = {
        source: FakeBulkConnector(source, [r for country in CENTRES for r in town(source, country, per_country)])
        for source in ("overture", "foursquare_os")
    }
    for connector in connectors.values():
        outcome = ingest_release(
            connector,
            connector.release(RELEASE),
            [Country(code=code) for code in CENTRES],
            lake,
            taxonomy_version="test",
        )
        assert outcome.usable, outcome.reasons
    return lake, connectors


# One Overture place as the local pipeline's flat extract row (`fetch_region`'s 19 columns).
def overture_row(place_id: str, name: str | None, **fields) -> dict:
    row = {
        "id": place_id,
        "name": name,
        "confidence": 0.9,
        "websites": [],
        "emails": [],
        "phones": [],
        "socials": [],
        "address": "1 George St",
        "locality": "Sydney",
        "postcode": "2000",
        "region": "NSW",
        "country": "AU",
        "operating_status": None,
        "basic_category": "dental_clinic",
        "category": "dental_clinic",
        "hierarchy": ["health_care", "outpatient_care_facility", "dental_clinic"],
        "alternates": None,
        "lng": 151.21,
        "lat": -33.87,
    }
    return row | fields


_FLAT = {
    "id": "VARCHAR", "name": "VARCHAR", "confidence": "DOUBLE", "websites": "VARCHAR[]", "emails": "VARCHAR[]",
    "phones": "VARCHAR[]", "socials": "VARCHAR[]", "address": "VARCHAR", "locality": "VARCHAR",
    "postcode": "VARCHAR", "region": "VARCHAR", "country": "VARCHAR", "operating_status": "VARCHAR",
    "basic_category": "VARCHAR", "category": "VARCHAR", "hierarchy": "VARCHAR[]", "alternates": "VARCHAR[]", "lng": "DOUBLE", "lat": "DOUBLE",
    "brand": "VARCHAR", "brand_wikidata": "VARCHAR", "datasets": "VARCHAR[]",
}  # fmt: skip


def _load_flat(con: duckdb.DuckDBPyConnection, rows: list[dict], directory: Path) -> None:
    staged = directory / "rows.ndjson"
    directory.mkdir(parents=True, exist_ok=True)
    staged.write_text("\n".join(json.dumps(row) for row in rows))
    columns = "{" + ", ".join(f"'{name}': '{kind}'" for name, kind in _FLAT.items()) + "}"
    con.execute(f"CREATE TABLE flat AS SELECT * FROM read_json('{staged}', format='newline_delimited', columns={columns})")


def write_v1_extract(home: Path, bbox: BBox, rows: list[dict], release: str = RELEASE) -> Path:
    """The file `fetch_region` would have left for this box, so `OvertureExtract` reads it without a download."""
    path = overture.region_cache_path(bbox, home, release)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    _load_flat(con, rows, home / "scratch-v1")
    con.execute(f"COPY (SELECT * EXCLUDE (brand, brand_wikidata, datasets) FROM flat) TO '{path}' (FORMAT parquet)")
    con.close()
    return path


def write_region_file(lake_dir: Path, bbox: BBox, rows: list[dict], release: str = RELEASE) -> Path:
    """The file `worker-search` leaves for a region in the places lake (`RegionFiles`), with the same columns."""
    from prospektor.sources.bulk.overture import OvertureConnector

    connector = OvertureConnector()
    path = connector.region_path(connector.release(release), bbox, lake_dir / "regions" / "overture")
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    _load_flat(con, [{"brand": None, "brand_wikidata": None, "datasets": []} | row for row in rows], lake_dir / "scratch-region")
    con.execute(f"COPY (SELECT * FROM flat) TO '{path}' (FORMAT parquet)")
    con.close()
    return path


def write_overture_release(directory: Path, rows: list[dict]) -> str:
    """The same rows in Overture's own nested layout. Returns the location a connector reads."""
    path = directory / "release.parquet"
    con = duckdb.connect()
    _load_flat(con, rows, directory)
    con.execute(
        f"""
        COPY (
            SELECT id, {{'primary': name}} AS names, confidence, websites, emails, phones, socials,
                   [{{'freeform': address, 'locality': locality, 'postcode': postcode, 'region': region,
                      'country': country}}] AS addresses,
                   operating_status, basic_category,
                   {{'primary': category, 'hierarchy': hierarchy, 'alternates': alternates}} AS taxonomy,
                   {{'xmin': lng, 'xmax': lng, 'ymin': lat, 'ymax': lat}} AS bbox,
                   {{'wikidata': brand_wikidata, 'names': {{'primary': brand}}}} AS brand,
                   list_transform(coalesce(datasets, ['meta']), d -> {{'dataset': d}}) AS sources
            FROM flat
        ) TO '{path}' (FORMAT parquet)
        """
    )
    con.close()
    return str(path)
