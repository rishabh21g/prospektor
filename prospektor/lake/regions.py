"""A source read one region at a time (Overture): the region's raw rows are copied to one local file,
with no work per row, and only the rows a search asks for are normalised.

Ingesting a region whole into the lake normalises every place in it, in every category, before the
first answer: minutes for a large city. A search needs a few thousand of those rows at most.
"""

import os
from pathlib import Path
from typing import Any

import duckdb

from prospektor.core.models import BBox
from prospektor.discovery import overture
from prospektor.lake.locks import FileLocks, Lock
from prospektor.lake.schema import CELL_DEG, cell_width_deg
from prospektor.sources.base import Dropped
from prospektor.sources.bulk.overture import DEFAULT_MEMORY, MEMORY_ENV, OvertureConnector
from prospektor.sources.record import PlaceRecord

MIN_PLACES_PER_LOCALITY = 3
_OPEN = "name IS NOT NULL AND coalesce(operating_status, 'open') <> 'permanently_closed'"


class RegionFiles:
    def __init__(self, connector: OvertureConnector, directory: Path, lock: Lock | None = None):
        self._connector = connector
        self._directory = directory / "regions" / connector.spec.name
        self._lock = lock or FileLocks(self._directory / "locks")
        self.source = connector.spec.name

    def _path(self, release: str, bbox: BBox) -> Path:
        return self._connector.region_path(self._connector.release(release), bbox, self._directory)

    def is_local(self, release: str, bbox: BBox) -> bool:
        return self._path(release, bbox).exists()

    def local_file(self, release: str, bbox: BBox) -> Path | None:
        """The region's file when a search already fetched it; never downloads."""
        path = self._path(release, bbox)
        return path if path.exists() else None

    def fetch(self, release: str, bbox: BBox) -> None:
        """Have the region's file on disk: the slow step of a region's first search."""
        self._file(release, bbox)

    def _file(self, release: str, bbox: BBox) -> Path:
        """The region's file, downloaded once: two searches of a new region wait on one lock."""
        path = self._path(release, bbox)
        if path.exists():
            return path
        with self._lock(path.name):
            return self._connector.region_file(self._connector.release(release), bbox, self._directory)

    def _records(self, release: str, bbox: BBox, where: str, params: list[Any], setup=None) -> list[PlaceRecord]:
        con = duckdb.connect(config={"memory_limit": os.environ.get(MEMORY_ENV, DEFAULT_MEMORY), "threads": 2})
        try:
            if setup:
                setup(con)
            cursor = con.execute(f"SELECT r.* FROM read_parquet(?) r WHERE {where}", [str(self._file(release, bbox)), *params])
            names = [column[0] for column in cursor.description]
            dropped = Dropped()
            found = (self._connector.normalise(dict(zip(names, row)), release, dropped) for row in cursor.fetchall())
            return [record for record in found if record is not None]
        finally:
            con.close()

    def candidates(self, release: str, bbox: BBox, category_ids: list[str]) -> list[PlaceRecord]:
        """Named, open places of the box in any of the categories. `category_ids` is already expanded.

        Overture's names are the canonical ids, so the file is filtered on them as the local extract is,
        alternates included; a record's own `category_ids` stay its hierarchy, so its primary is unchanged.
        """
        matches, times = overture.in_categories(overture.columns_of(self._file(release, bbox)))
        return self._records(release, bbox, f"{_OPEN} AND {matches}", [category_ids] * times)

    def companions(self, release: str, bbox: BBox, candidates: list[PlaceRecord]) -> list[PlaceRecord]:
        """Places of any category within a cell of a candidate: what may be the same business."""
        points = sorted({(c.lat, c.lng) for c in candidates if c.lat is not None and c.lng is not None})
        if not points:
            return []
        boxes = [(lat - CELL_DEG, lat + CELL_DEG, lng - cell_width_deg(int(lat // CELL_DEG)), lng + cell_width_deg(int(lat // CELL_DEG))) for lat, lng in points]

        def setup(con: duckdb.DuckDBPyConnection) -> None:
            con.execute("CREATE TEMP TABLE near (south DOUBLE, north DOUBLE, west DOUBLE, east DOUBLE)")
            con.executemany("INSERT INTO near VALUES (?, ?, ?, ?)", boxes)

        where = "r.name IS NOT NULL AND EXISTS (SELECT 1 FROM near n WHERE r.lat BETWEEN n.south AND n.north AND r.lng BETWEEN n.west AND n.east)"
        keys = {(c.source, c.source_record_id) for c in candidates}
        return [r for r in self._records(release, bbox, where, [], setup) if (r.source, r.source_record_id) not in keys]

    def place_postcodes(self, release: str, bbox: BBox) -> dict[str, set[str]]:
        """Every locality name in the box (all categories), squashed to a-z0-9, with its postcodes."""
        rows = duckdb.execute(
            """
            SELECT regexp_replace(lower(locality), '[^a-z0-9]', '', 'g') AS place, list(DISTINCT postcode)
            FROM read_parquet(?) WHERE locality IS NOT NULL GROUP BY place HAVING count(*) >= ?
            """,
            [str(self._file(release, bbox)), MIN_PLACES_PER_LOCALITY],
        ).fetchall()
        return {place: {postcode for postcode in postcodes if postcode} for place, postcodes in rows if place}
