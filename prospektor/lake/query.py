"""Reading the lake at search time: release pinned, read-only, memory-limited."""

import os
from collections.abc import Iterable
from typing import Any

import duckdb

from prospektor.core.models import BBox
from prospektor.core.normalize import domain_of
from prospektor.lake.layout import Lake
from prospektor.lake.schema import CELL_DEG, RECORD_COLUMNS, cells_near, from_row
from prospektor.sources.errors import SourceUnavailable
from prospektor.sources.record import PlaceRecord

MEMORY_ENV = "PROSPEKTOR_DUCKDB_MEMORY_LIMIT"
DEFAULT_MEMORY = "768MB"
THREADS = 2
# A locality seen on fewer places than this is more likely a typo than a place name.
MIN_PLACES_PER_LOCALITY = 3
# How far outside the search box a companion may sit: the dedupe distance, with slack.
_PAD_DEG = 2 * CELL_DEG

# source -> release. A search pins this once and reads only these releases.
Pins = dict[str, str]

_COLUMNS = ", ".join(RECORD_COLUMNS)
_IN_BOX = "lng BETWEEN ? AND ? AND lat BETWEEN ? AND ?"


def _intersects(a: BBox, b: BBox) -> bool:
    return a.west <= b.east and b.west <= a.east and a.south <= b.north and b.south <= a.north


def _padded(bbox: BBox, pad: float) -> BBox:
    return BBox(west=bbox.west - 2 * pad, south=bbox.south - pad, east=bbox.east + 2 * pad, north=bbox.north + pad)


def _box(bbox: BBox) -> list[float]:
    return [bbox.west, bbox.east, bbox.south, bbox.north]


def _unique(records: Iterable[PlaceRecord]) -> list[PlaceRecord]:
    """Overlapping local extracts hold a place twice; a search wants it once."""
    return list({(record.source, record.source_record_id): record for record in records}.values())


class LakeReader:
    def __init__(self, lake: Lake, memory_limit: str | None = None, threads: int = THREADS):
        self._lake = lake
        self._memory = memory_limit or os.environ.get(MEMORY_ENV, DEFAULT_MEMORY)
        self._threads = threads

    def files(self, pins: Pins, bbox: BBox) -> list[str]:
        """Files of the pinned releases that can hold a place in the box, chosen from manifests alone."""
        chosen = []
        for source, release in sorted(pins.items()):
            countries = self._lake.countries(source, release)
            if not countries:
                raise SourceUnavailable(f"{source} has no release {release} in the lake")
            for country in countries:
                manifest = self._lake.manifest(source, release, country)
                directory = self._lake.partition_dir(source, release, country)
                chosen += [
                    str(directory / entry.name)
                    for entry in manifest.files
                    if entry.bbox is not None and _intersects(entry.bbox, bbox)
                ]
        return chosen

    def _connect(self) -> duckdb.DuckDBPyConnection:
        # In memory and only ever SELECTs over the named files: the lake itself is never written here.
        return duckdb.connect(":memory:", config={"memory_limit": self._memory, "threads": self._threads})

    def _rows(self, files: list[str], where: str, params: list[Any], setup=None) -> list[PlaceRecord]:
        if not files:
            return []
        con = self._connect()
        try:
            if setup:
                setup(con)
            cursor = con.execute(
                f"SELECT {_COLUMNS} FROM read_parquet(?, union_by_name = true) p WHERE {where}", [files, *params]
            )
            names = [column[0] for column in cursor.description]
            return _unique(from_row(dict(zip(names, row))) for row in cursor.fetchall())
        finally:
            con.close()

    def candidates(self, pins: Pins, bbox: BBox, category_ids: list[str]) -> list[PlaceRecord]:
        """Named, open storefronts in the box in any of the categories, from every pinned source.

        `category_ids` is already expanded to descendants by the taxonomy.
        """
        where = f"""{_IN_BOX} AND record_kind = 'storefront' AND name IS NOT NULL
            AND operating_status <> 'permanently_closed' AND list_has_any(category_ids, ?)"""
        return self._rows(self.files(pins, bbox), where, [*_box(bbox), category_ids])

    def companions(self, pins: Pins, bbox: BBox, candidates: list[PlaceRecord]) -> list[PlaceRecord]:
        """Records of any category that may be the same business as a candidate: same cell, domain or phone."""
        if not candidates:
            return []
        keys = {(c.source, c.source_record_id) for c in candidates}
        cells = {cell for c in candidates if c.lat is not None for cell in cells_near(c.lat, c.lng)}
        domains = {domain for c in candidates for site in c.websites if (domain := domain_of(site.value))}
        phones = sorted({phone.value for c in candidates for phone in c.phones})

        def setup(con: duckdb.DuckDBPyConnection) -> None:
            con.execute("CREATE TEMP TABLE candidate_cells (cell_row INTEGER, cell_col INTEGER)")
            con.execute("CREATE TEMP TABLE candidate_domains (domain VARCHAR)")
            if cells:
                con.executemany("INSERT INTO candidate_cells VALUES (?, ?)", sorted(cells))
            if domains:
                con.executemany("INSERT INTO candidate_domains VALUES (?)", [(d,) for d in sorted(domains)])

        padded = _padded(bbox, _PAD_DEG)
        where = f"""{_IN_BOX} AND name IS NOT NULL AND (
            (cell_row, cell_col) IN (SELECT (cell_row, cell_col) FROM candidate_cells)
            OR domain IN (SELECT domain FROM candidate_domains)
            OR list_has_any(phone_values, ?))"""
        found = self._rows(self.files(pins, padded), where, [*_box(padded), phones], setup)
        return [record for record in found if (record.source, record.source_record_id) not in keys]

    def place_postcodes(self, pins: Pins, bbox: BBox) -> dict[str, set[str]]:
        """Every locality name in the box (all sources, all categories), squashed to a-z0-9, with its postcodes."""
        files = self.files(pins, bbox)
        if not files:
            return {}
        con = self._connect()
        try:
            # A place two sources both list counts once per source, as it would in two separate extracts.
            rows = con.execute(
                f"""
                SELECT regexp_replace(lower(locality), '[^a-z0-9]', '', 'g') AS place, list(DISTINCT postcode)
                FROM (SELECT DISTINCT source, source_record_id, locality, postcode
                      FROM read_parquet(?, union_by_name = true) WHERE {_IN_BOX} AND locality IS NOT NULL)
                GROUP BY place HAVING count(*) >= ?
                """,
                [files, *_box(bbox), MIN_PLACES_PER_LOCALITY],
            ).fetchall()
        finally:
            con.close()
        return {place: {postcode for postcode in postcodes if postcode} for place, postcodes in rows if place}

    def count(self, pins: Pins, bbox: BBox, category_ids: list[str]) -> dict[str, int]:
        """Candidates per source before entity resolution, for the API's estimate."""
        files = self.files(pins, bbox)
        if not files:
            return {}
        con = self._connect()
        try:
            rows = con.execute(
                f"""
                SELECT source, count(DISTINCT source_record_id) FROM read_parquet(?, union_by_name = true)
                WHERE {_IN_BOX} AND record_kind = 'storefront' AND name IS NOT NULL
                  AND operating_status <> 'permanently_closed' AND list_has_any(category_ids, ?)
                GROUP BY source
                """,
                [files, *_box(bbox), category_ids],
            ).fetchall()
        finally:
            con.close()
        return dict(rows)
