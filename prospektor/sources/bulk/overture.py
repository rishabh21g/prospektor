"""Overture Places as the first bulk connector.

The release catalogue and the S3 location are the local pipeline's (`prospektor/discovery/overture.py`);
the projection is its `fetch_region` with the brand and the contributing datasets added.
"""

import os
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import duckdb
import httpx

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial
from prospektor.core.models import BBox
from prospektor.discovery.overture import _RELEASE_RE, _SOURCE, CATALOG_URL
from prospektor.lake.schema import release_date
from prospektor.sources.base import Country, Dropped, ExtractStats, Release, Scope, standard_reasons
from prospektor.sources.bulk import normalise
from prospektor.sources.errors import SourceError
from prospektor.sources.record import Address, PlaceRecord
from prospektor.sources.spec import Capability, Licence, Provides, SourceSpec
from prospektor.taxonomy.mapping import load_mapping

SPEC = SourceSpec(
    name="overture",
    kind="bulk",
    capabilities=frozenset({Capability.DISCOVER}),
    provides=frozenset(
        {Provides.PHONE, Provides.WEBSITE, Provides.EMAIL, Provides.SOCIALS, Provides.COORDINATES, Provides.BRAND}
    ),
    licence=Licence(
        name="CDLA-Permissive-2.0",
        url="https://docs.overturemaps.org/attribution/",
        attribution="© Overture Maps Foundation, overturemaps.org",
    ),
    data_scope="shared",
    default_enabled=True,
)

_STATUSES = {"open", "temporarily_closed", "permanently_closed"}
_BATCH = 5_000

# What one region copy may hold in memory, well under the search worker's own limit.
MEMORY_ENV = "PROSPEKTOR_DUCKDB_MEMORY_LIMIT"
DEFAULT_MEMORY = "384MB"

_PROJECTION = """
    id,
    names.primary AS name,
    confidence,
    websites,
    emails,
    phones,
    socials,
    addresses[1].freeform AS address,
    addresses[1].locality AS locality,
    addresses[1].postcode AS postcode,
    addresses[1].region AS region,
    addresses[1].country AS country,
    operating_status,
    basic_category,
    taxonomy.primary AS category,
    taxonomy.hierarchy AS hierarchy,
    taxonomy.alternates AS alternates,
    bbox.xmin AS lng,
    bbox.ymin AS lat,
    brand.names.primary AS brand,
    brand.wikidata AS brand_wikidata,
    list_transform(sources, s -> s.dataset) AS datasets
"""


def _fetch_catalog() -> dict[str, Any]:
    response = httpx.get(CATALOG_URL, timeout=10)
    response.raise_for_status()
    return response.json()


def _where(scope: Scope) -> str:
    box = scope if isinstance(scope, BBox) else scope.bbox
    clauses = []
    if box is not None:
        # Row-group statistics on the bbox columns skip most of a worldwide file, as in the local pipeline.
        clauses.append(
            f"bbox.xmin BETWEEN {box.west} AND {box.east} AND bbox.ymin BETWEEN {box.south} AND {box.north}"
        )
    if isinstance(scope, Country):
        if not scope.code.isalpha():
            raise ValueError(f"unexpected country: {scope.code!r}")
        clauses.append(f"addresses[1].country = '{scope.code}'")
    return " AND ".join(clauses) or "true"


def _scope_key(scope: Scope) -> str:
    if isinstance(scope, Country):
        return scope.code
    return f"{scope.west:.3f}_{scope.south:.3f}_{scope.east:.3f}_{scope.north:.3f}"


class OvertureConnector:
    spec = SPEC

    def __init__(self, location: str = _SOURCE, fetch_catalog: Callable[[], dict[str, Any]] = _fetch_catalog):
        self._location = location
        self._fetch_catalog = fetch_catalog

    def release(self, release_id: str) -> Release:
        """A release by name, for a caller that already knows which one it reads (local mode, a pinned search)."""
        if not _RELEASE_RE.fullmatch(release_id):
            raise ValueError(f"unexpected release name: {release_id!r}")
        return Release(
            id=release_id, published_on=release_date(release_id), location=self._location.format(release=release_id)
        )

    def list_releases(self) -> list[Release]:
        """Every release the catalogue lists, newest first. No fallback: the lake's own copy is the fallback."""
        try:
            catalog = self._fetch_catalog()
            names = {link["href"].rstrip("/").split("/")[-2] for link in catalog["links"] if link["rel"] == "child"}
            names.add(catalog["latest"])
        except (httpx.HTTPError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise SourceError(f"the Overture release catalogue could not be read: {type(error).__name__}") from error
        unexpected = sorted(name for name in names if not _RELEASE_RE.fullmatch(name))
        if unexpected:
            raise SourceError(f"unexpected Overture release names: {unexpected}", retry=False)
        return [self.release(name) for name in sorted(names, reverse=True)]

    def region_path(self, release: Release, scope: Scope, work_dir: Path) -> Path:
        return work_dir / f"overture-{release.id}-{_scope_key(scope)}.parquet"

    def region_file(self, release: Release, scope: Scope, work_dir: Path) -> Path:
        """The scope's raw rows as one local file, kept so a restart does not read the source again.

        A download left by a run that was killed is deleted first.
        """
        raw = self.region_path(release, scope, work_dir)
        if raw.exists():
            return raw
        work_dir.mkdir(parents=True, exist_ok=True)
        clear_dead_partials(work_dir, f"{raw.name}.")
        partial, alive = claim_partial(raw)
        # Bounded and spilling to disk: a large region must slow down, not take the worker's memory.
        con = duckdb.connect(config={"memory_limit": os.environ.get(MEMORY_ENV, DEFAULT_MEMORY), "threads": 2})
        try:
            con.execute(f"SET temp_directory = '{partial}.tmp'; SET preserve_insertion_order = false;")
            if release.location.startswith("s3://"):
                con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
            con.execute(
                f"""
                COPY (SELECT {_PROJECTION} FROM read_parquet('{release.location}') WHERE {_where(scope)})
                TO '{partial}' (FORMAT parquet)
                """
            )
        except duckdb.Error as error:
            partial.unlink(missing_ok=True)
            # A missing column is a schema change upstream; anything else is worth another attempt.
            raise SourceError(
                f"overture {release.id}: {error}", retry=not isinstance(error, duckdb.BinderException)
            ) from error
        finally:
            con.close()
            shutil.rmtree(f"{partial}.tmp", ignore_errors=True)
            release_partial(alive)
        partial.replace(raw)
        return raw

    def records(self, release: Release, scope: Scope, work_dir: Path, dropped: Dropped) -> Iterator[PlaceRecord]:
        raw = self.region_file(release, scope, work_dir)
        con = duckdb.connect()
        try:
            cursor = con.execute("SELECT * FROM read_parquet(?)", [str(raw)])
            names = [column[0] for column in cursor.description]
            while rows := cursor.fetchmany(_BATCH):
                for row in rows:
                    record = self.normalise(dict(zip(names, row)), release.id, dropped)
                    if record is not None:
                        yield record
        finally:
            con.close()

    def normalise(self, row: dict[str, Any], release: str, dropped: Dropped | None = None) -> PlaceRecord | None:
        dropped = dropped if dropped is not None else Dropped()
        name = (row["name"] or "").strip()
        country = row["country"]
        if not name:
            dropped.no_name += 1
            return None
        if not country:
            dropped.no_country += 1
            return None
        fetched = release_date(release)
        datasets = normalise.unique(row.get("datasets") or [])
        # The first dataset is the one the record itself came from; the rest contributed properties.
        provenance = {"upstream": datasets[0] if datasets else None}
        categories = normalise.unique([*(row["hierarchy"] or []), row["basic_category"]])
        status = row["operating_status"]
        return PlaceRecord(
            source="overture",
            source_record_id=row["id"],
            release=release,
            fetched_at=fetched,
            name=name,
            brand=row.get("brand"),
            brand_wikidata=row.get("brand_wikidata"),
            source_categories=categories,
            category_ids=load_mapping("overture").canonical(categories),
            address=Address(
                freeform=row["address"],
                locality=row["locality"],
                region=row["region"],
                postcode=row["postcode"],
                country=country,
            ),
            lat=round(row["lat"], 6),
            lng=round(row["lng"], 6),
            geo_precision="point",
            websites=normalise.websites(row["websites"] or [], "overture", fetched, **provenance),
            phones=normalise.phones(row["phones"] or [], country, "overture", fetched, **provenance),
            emails=normalise.emails(row["emails"] or [], "overture", fetched, **provenance),
            socials=normalise.unique(row["socials"] or []),
            operating_status=status if status in _STATUSES else "unknown",
            source_confidence=row["confidence"],
            upstreams=datasets,
            data_scope="shared",
        )

    def validate(self, stats: ExtractStats, previous: ExtractStats | None) -> list[str]:
        return standard_reasons(stats, previous)


