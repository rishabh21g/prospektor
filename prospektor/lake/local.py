"""Local mode's lake: a region is extracted on demand into `$PROSPEKTOR_HOME/lake/` and reused afterwards.

Same layout as the shared lake. A partition filled this way holds only
the extracted boxes, which its manifest lists; it is the lake itself, not a cache, and is never evicted.
"""

import hashlib
import shutil

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial, write_atomic
from prospektor.core.models import BBox
from prospektor.lake import writer
from prospektor.lake.ingest import default_lock
from prospektor.lake.layout import MANIFEST, Lake, Manifest
from prospektor.lake.locks import Lock
from prospektor.lake.schema import SCHEMA_VERSION
from prospektor.sources.base import BulkConnector, Dropped, ExtractStats, Release
from prospektor.sources.record import require_shared

EXTRACTS = "_extracts.json"


def _key(bbox: BBox) -> str:
    # The local pipeline's cache key: the box to three decimals (prospektor/discovery/overture.py).
    text = f"{bbox.west:.3f}|{bbox.south:.3f}|{bbox.east:.3f}|{bbox.north:.3f}"
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _contains(outer: BBox, inner: BBox) -> bool:
    return (
        outer.west <= inner.west and outer.south <= inner.south
        and outer.east >= inner.east and outer.north >= inner.north
    )  # fmt: skip


def _extracted(lake: Lake, source: str, release: str) -> list[BBox]:
    """Boxes fully extracted for this release, including ones that held no places."""
    path = lake.release_dir(source, release) / EXTRACTS
    if not path.exists():
        return []
    return [BBox.model_validate_json(line) for line in path.read_text().splitlines() if line]


def is_extracted(lake: Lake, source: str, release: str, bbox: BBox) -> bool:
    """Whether the lake can answer a query for this box without reading the source."""
    if lake.release_info(source, release) is not None:
        return True
    return any(_contains(done, bbox) for done in _extracted(lake, source, release))


def extract_bbox(
    connector: BulkConnector,
    release: Release,
    bbox: BBox,
    lake: Lake,
    *,
    taxonomy_version: str,
    lock: Lock | None = None,
) -> None:
    """Extract one bounding box into the lake, unless it is already covered.

    Two searches of the same new region wait on one lock: the second finds the box extracted.
    """
    source = connector.spec.name
    require_shared(connector.spec.data_scope, "the places lake")
    lock = lock or default_lock(lake)
    with lock(f"{source}/{release.id}"):
        if is_extracted(lake, source, release.id, bbox):
            return
        staging = lake.staging_dir(source, release.id)
        # A run that was killed never reached its `finally`: its scratch is deleted by the next one.
        clear_dead_partials(staging, "bbox=")
        scratch, alive = claim_partial(staging / f"bbox={_key(bbox)}")
        try:
            dropped = Dropped()
            records = connector.records(release, bbox, staging / "work", dropped)
            for country, staged in sorted(writer.stage(records, scratch / "staged").items()):
                directory = lake.partition_dir(source, release.id, country)
                files = writer.write_files(staged.path, directory, prefix=f"bbox-{_key(bbox)}")
                before = lake.manifest(source, release.id, country)
                manifest = Manifest(
                    schema_version=SCHEMA_VERSION,
                    source=source,
                    release=release.id,
                    country=country,
                    complete=False,
                    extracts=[*(before.extracts if before else []), bbox],
                    rows=(before.rows if before else 0) + staged.stats.rows,
                    files=[*(before.files if before else []), *files],
                    stats=(before.stats if before else ExtractStats()).add(staged.stats),
                    taxonomy_version=taxonomy_version,
                )
                # The manifest is replaced last, so a reader never sees a file that is half written.
                write_atomic(directory / MANIFEST, manifest.model_dump_json(indent=2))
            done = [*_extracted(lake, source, release.id), bbox]
            write_atomic(
                lake.release_dir(source, release.id) / EXTRACTS,
                "\n".join(box.model_dump_json() for box in done),
            )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
            shutil.rmtree(staging / "work", ignore_errors=True)
            release_partial(alive)
