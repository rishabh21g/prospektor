"""Records to sorted Parquet files with a manifest. Nothing is visible to a reader until its manifest names it."""

import gzip
import hashlib
import json
import shutil
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import duckdb

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial, unique_partial
from prospektor.core.models import BBox
from prospektor.lake.layout import FileEntry
from prospektor.lake.schema import COLUMNS, GEO_METADATA, to_row
from prospektor.sources.base import ExtractStats
from prospektor.sources.record import PlaceRecord, require_shared

ROW_GROUP_ROWS = 50_000
ROWS_PER_FILE = 1_000_000
# The sort's resident memory is about twice this (measured: 660 to 780 MB at 384MB), and the ingest
# runs in a service limited to 1024M.
MEMORY_LIMIT = "384MB"
THREADS = 2

# Staged rows are gzipped: as plain text one large country is tens of GB (Foursquare's US: 26 GB).
STAGED_SUFFIX = ".ndjson.gz"

_COUNTED = {"with_website": "websites", "with_phone": "phones", "with_email": "emails"}


@dataclass
class Staged:
    """One country's rows as gzipped newline-delimited JSON, waiting to be sorted into Parquet."""

    path: Path
    stats: ExtractStats = field(default_factory=ExtractStats)


def _count(stats: ExtractStats, record: PlaceRecord) -> None:
    stats.rows += 1
    for name, values in _COUNTED.items():
        if getattr(record, values):
            setattr(stats, name, getattr(stats, name) + 1)
    if record.category_ids:
        return
    stats.without_category += 1
    for category in record.source_categories:
        stats.unmapped_categories[category] = stats.unmapped_categories.get(category, 0) + 1


def stage(records: Iterable[PlaceRecord], directory: Path, only: str | None = None) -> dict[str, Staged]:
    """Write every record to its country's staging file. `only` drops, and counts, any other country."""
    directory.mkdir(parents=True, exist_ok=True)
    staged: dict[str, Staged] = {}
    handles: dict[str, IO[str]] = {}
    other = 0
    try:
        for record in records:
            # The lake is shared by every org, so customer-key data must never reach it.
            require_shared(record.data_scope, "the places lake")
            country = record.address.country
            if only is not None and country != only:
                other += 1
                continue
            if country not in staged:
                staged[country] = Staged(directory / f"{country}{STAGED_SUFFIX}")
                handles[country] = gzip.open(staged[country].path, "wt", encoding="utf-8", compresslevel=1)
            handles[country].write(json.dumps(to_row(record), ensure_ascii=False) + "\n")
            _count(staged[country].stats, record)
    finally:
        for handle in handles.values():
            handle.close()
    if only is not None:
        staged.setdefault(only, Staged(directory / f"{only}{STAGED_SUFFIX}"))
        staged[only].path.touch()
        staged[only].stats.dropped_other_country = other
    return staged


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _columns_sql() -> str:
    staged = {name: "VARCHAR" if name == "geometry" else kind for name, kind in COLUMNS.items()}
    return "{" + ", ".join(f"'{name}': '{kind}'" for name, kind in staged.items()) + "}"


def _select_sql() -> str:
    return ", ".join("unhex(geometry) AS geometry" if name == "geometry" else name for name in COLUMNS)


def _chunks(con: duckdb.DuckDBPyConnection, rows_per_file: int) -> Iterator[tuple]:
    yield from con.execute(
        """
        SELECT (rn - 1) // ? AS chunk, count(*), min(lng), min(lat), max(lng), max(lat), min(zkey), max(zkey)
        FROM staged GROUP BY chunk ORDER BY chunk
        """,
        [rows_per_file],
    ).fetchall()


def write_files(
    staged: Path,
    out_dir: Path,
    prefix: str = "part",
    *,
    rows_per_file: int = ROWS_PER_FILE,
    row_group_rows: int = ROW_GROUP_ROWS,
    memory_limit: str = MEMORY_LIMIT,
) -> list[FileEntry]:
    """Sort one staging file by the Z-order key and write it as Parquet files of at most rows_per_file rows.

    Each file is written under a temporary name and renamed, so a file with its final name is whole.
    A sort left in `out_dir` by a run that was killed is deleted first.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    clear_dead_partials(out_dir, f"{prefix}.sort.")
    if staged.stat().st_size == 0:
        return []
    work, alive = claim_partial(out_dir / f"{prefix}.sort")
    con = duckdb.connect(
        str(work),
        config={
            "memory_limit": memory_limit,
            "temp_directory": f"{work}.tmp",
            "threads": THREADS,
            # The rows are numbered by the sort, so the order they were read in need not be kept in memory.
            "preserve_insertion_order": False,
        },
    )
    try:
        # Rows without coordinates (register records) sort last, by postcode.
        con.execute(
            f"""
            CREATE TABLE staged AS
            SELECT {_select_sql()},
                   row_number() OVER (ORDER BY zkey NULLS LAST, postcode, source_record_id) AS rn
            FROM read_json('{staged}', format = 'newline_delimited', columns = {_columns_sql()})
            """
        )
        entries = []
        for chunk, rows, west, south, east, north, zkey_min, zkey_max in _chunks(con, rows_per_file):
            name = f"{prefix}-{chunk:05d}.parquet"
            partial = unique_partial(out_dir / name)
            con.execute(
                f"""
                COPY (SELECT * EXCLUDE (rn) FROM staged WHERE (rn - 1) // {rows_per_file} = {chunk} ORDER BY rn)
                TO '{partial}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {row_group_rows},
                                KV_METADATA {{geo: '{GEO_METADATA}'}})
                """
            )
            partial.replace(out_dir / name)
            bbox = BBox(west=west, south=south, east=east, north=north) if west is not None else None
            entries.append(
                FileEntry(
                    name=name,
                    rows=rows,
                    bytes=(out_dir / name).stat().st_size,
                    sha256=_sha256(out_dir / name),
                    bbox=bbox,
                    zkey_min=zkey_min,
                    zkey_max=zkey_max,
                )
            )
        return entries
    finally:
        con.close()
        work.unlink(missing_ok=True)
        Path(f"{work}.wal").unlink(missing_ok=True)
        shutil.rmtree(f"{work}.tmp", ignore_errors=True)
        release_partial(alive)
