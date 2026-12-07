"""Ingest of a bulk source into the lake: one country partition at a time, then the release as a whole.

A partition is built in a scratch directory and renamed into place with its manifest, so it either
exists whole or not at all, and a restarted ingest skips the ones that exist.
"""

import fcntl
import os
import shutil
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from pydantic import BaseModel

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial, write_atomic
from prospektor.lake import writer
from prospektor.lake.layout import MANIFEST, Lake, Manifest, ReleaseInfo
from prospektor.lake.locks import FileLocks, Lock
from prospektor.lake.schema import SCHEMA_VERSION
from prospektor.sources.base import BulkConnector, Country, Dropped, ExtractStats, Release
from prospektor.sources.errors import SourceError
from prospektor.sources.record import require_shared

# Generic release checks. Estimates until a second release has been ingested.
MAX_ROW_CHANGE = 0.20
BIG_COUNTRY_ROWS = 10_000
MAX_COUNTRY_LOSS = 0.5
# Partitions built at once. Each is a DuckDB sort with its own memory limit, and two of them do not
# fit the memory of the service the ingest runs in.
INGEST_WORKERS = 1


class IngestOutcome(BaseModel):
    """What an ingest wrote and whether it may be used. `reasons` empty means the release is usable."""

    source: str
    release: str
    countries: dict[str, int]
    rows: int
    bytes: int
    files: int
    stats: ExtractStats
    reasons: list[str]

    @property
    def usable(self) -> bool:
        return not self.reasons


def default_lock(lake: Lake) -> Lock:
    return FileLocks(lake.root / "staging" / "locks")


def require_free(lake: Lake, min_free_bytes: int) -> None:
    """Stop before the disk is full: the lake shares it with the database. Retried by the next run."""
    if not min_free_bytes:
        return
    lake.root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(lake.root).free
    if free < min_free_bytes:
        raise SourceError(f"the lake's disk has {free >> 20} MB free; an ingest needs {min_free_bytes >> 20} MB")


def _release_mark(lake: Lake, source: str, release: str) -> Path:
    return lake.root / "staging" / "locks" / f"ingesting_{source}_{release}.lock"


@contextmanager
def _ingesting(lake: Lake, source: str, release: str) -> Iterator[None]:
    """Held, shared, while a release is ingested, so another release's ingest leaves its scratch alone."""
    path = _release_mark(lake, source, release)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as mark:
        fcntl.flock(mark, fcntl.LOCK_SH)
        yield


def _drop_other_releases(lake: Lake, source: str, release: str) -> None:
    """Scratch of the source's other releases that no ingest is writing: nothing will resume it."""
    parent = lake.staging_dir(source, release).parent
    if not parent.is_dir():
        return
    for found in parent.iterdir():
        if found.name == release or not found.is_dir():
            continue
        # Held exclusively while deleting, so an ingest of that release waits instead of writing into it.
        with open(_release_mark(lake, source, found.name), "a") as mark:
            try:
                fcntl.flock(mark, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            shutil.rmtree(found, ignore_errors=True)


def _install(built: Path, target: Path) -> bool:
    """Move a finished partition into place. False when another ingest got there first."""
    try:
        os.rename(built, target)
    except OSError:
        if (target / MANIFEST).exists():
            return False
        raise
    return True


def ingest_partition(
    connector: BulkConnector,
    release: Release,
    country: Country,
    lake: Lake,
    *,
    taxonomy_version: str,
    lock: Lock | None = None,
    rows_per_file: int = writer.ROWS_PER_FILE,
    row_group_rows: int = writer.ROW_GROUP_ROWS,
    min_free_bytes: int = 0,
) -> Manifest:
    """Write one (source, release, country) partition, unless it is already there."""
    source = connector.spec.name
    require_shared(connector.spec.data_scope, "the places lake")
    target = lake.partition_dir(source, release.id, country.code)
    lock = lock or default_lock(lake)
    with lock(f"{source}/{release.id}/{country.code}"):
        existing = lake.manifest(source, release.id, country.code)
        if existing is not None and existing.complete:
            return existing
        staging = lake.staging_dir(source, release.id)
        # Downloads live in one directory per release that survives a crash, so a restart reuses them.
        work = staging / "work"
        work.mkdir(parents=True, exist_ok=True)
        # A run that was killed never reached its `finally`: its scratch is deleted by the next one.
        clear_dead_partials(staging, f"country={country.code}.")
        require_free(lake, min_free_bytes)
        scratch, alive = claim_partial(staging / f"country={country.code}")
        try:
            dropped = Dropped()
            records = connector.records(release, country, work, dropped)
            staged = writer.stage(records, scratch / "staged", only=country.code)[country.code]
            require_free(lake, min_free_bytes)
            stats = staged.stats.model_copy(
                update={"dropped_no_country": dropped.no_country, "dropped_no_name": dropped.no_name}
            )
            built = scratch / "partition"
            files = writer.write_files(
                staged.path, built, rows_per_file=rows_per_file, row_group_rows=row_group_rows
            )
            manifest = Manifest(
                schema_version=SCHEMA_VERSION,
                source=source,
                release=release.id,
                country=country.code,
                complete=True,
                rows=stats.rows,
                files=files,
                stats=stats,
                taxonomy_version=taxonomy_version,
            )
            write_atomic(built / MANIFEST, manifest.model_dump_json(indent=2))
            target.parent.mkdir(parents=True, exist_ok=True)
            current = lake.manifest(source, release.id, country.code)
            if target.exists() and not (current and current.complete):
                shutil.rmtree(target)  # bounding-box extracts, which the whole country replaces
            if not _install(built, target):
                return lake.manifest(source, release.id, country.code)
            return manifest
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            release_partial(alive)


def release_reasons(manifests: list[Manifest], lake: Lake, previous: ReleaseInfo | None) -> list[str]:
    """The checks that do not depend on the source: schema, files as written, and size against the last release."""
    reasons = []
    for manifest in manifests:
        if manifest.schema_version != SCHEMA_VERSION:
            reasons.append(f"{manifest.country}: schema version {manifest.schema_version}, not {SCHEMA_VERSION}")
        directory = lake.partition_dir(manifest.source, manifest.release, manifest.country)
        for entry in manifest.files:
            path = directory / entry.name
            if not path.exists() or path.stat().st_size != entry.bytes or writer._sha256(path) != entry.sha256:
                reasons.append(f"{manifest.country}/{entry.name} does not match its manifest")
    if previous is None or previous.rows == 0:
        return reasons
    rows = sum(manifest.rows for manifest in manifests)
    change = (rows - previous.rows) / previous.rows
    if abs(change) > MAX_ROW_CHANGE:
        reasons.append(f"rows changed by {change:+.0%} against release {previous.release}")
    now = {manifest.country: manifest.rows for manifest in manifests}
    for country, before in sorted(previous.countries.items()):
        if before > BIG_COUNTRY_ROWS and now.get(country, 0) < before * (1 - MAX_COUNTRY_LOSS):
            reasons.append(f"{country} fell from {before} rows to {now.get(country, 0)}")
    return reasons


def ingest_release(
    connector: BulkConnector,
    release: Release,
    countries: list[Country],
    lake: Lake,
    *,
    taxonomy_version: str,
    previous: ReleaseInfo | None = None,
    lock: Lock | None = None,
    workers: int = INGEST_WORKERS,
    rows_per_file: int = writer.ROWS_PER_FILE,
    row_group_rows: int = writer.ROW_GROUP_ROWS,
    min_free_bytes: int = 0,
) -> IngestOutcome:
    """Write every country, validate the release, and mark it usable only if nothing speaks against it.

    Safe to run twice at once and safe to run again after a crash: finished partitions are kept.
    """
    lock = lock or default_lock(lake)
    source = connector.spec.name

    def one(country: Country) -> Manifest:
        return ingest_partition(
            connector,
            release,
            country,
            lake,
            taxonomy_version=taxonomy_version,
            lock=lock,
            rows_per_file=rows_per_file,
            row_group_rows=row_group_rows,
            min_free_bytes=min_free_bytes,
        )

    # Held until every partition is written: the scratch of this release is in use until then.
    with _ingesting(lake, source, release.id):
        _drop_other_releases(lake, source, release.id)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            manifests = list(pool.map(one, countries))

    stats = ExtractStats()
    for manifest in manifests:
        stats = stats.add(manifest.stats)
    reasons = release_reasons(manifests, lake, previous)
    reasons += connector.validate(stats, previous.stats if previous else None)
    outcome = IngestOutcome(
        source=source,
        release=release.id,
        countries={manifest.country: manifest.rows for manifest in manifests},
        rows=stats.rows,
        bytes=sum(manifest.bytes for manifest in manifests),
        files=sum(len(manifest.files) for manifest in manifests),
        stats=stats,
        reasons=reasons,
    )
    if outcome.usable:
        with lock(f"{source}/{release.id}"):
            lake.write_release_info(
                ReleaseInfo(
                    schema_version=SCHEMA_VERSION,
                    source=source,
                    release=release.id,
                    upstream=release.location,
                    taxonomy_version=taxonomy_version,
                    countries=outcome.countries,
                    rows=outcome.rows,
                    bytes=outcome.bytes,
                    files=outcome.files,
                    stats=stats,
                )
            )
            shutil.rmtree(lake.staging_dir(source, release.id), ignore_errors=True)
    return outcome
