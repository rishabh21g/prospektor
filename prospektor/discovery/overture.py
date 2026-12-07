"""Discovery from Overture Maps Places.

A region is downloaded once (every category) into a local parquet file and
reused for later searches, since the remote read takes tens of seconds and a
local one takes milliseconds.
"""

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

import duckdb
import httpx

from prospektor.core.files import unique_partial, write_atomic
from prospektor.core.models import BBox

# Overture keeps a release for about 60 days, so the release is looked up rather than pinned.
CATALOG_URL = "https://stac.overturemaps.org/catalog.json"
FALLBACK_RELEASE = "2026-09-23.1"
_RELEASE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\.\d+")
_RELEASE_CHECK_SECONDS = 24 * 3600
_SOURCE = "s3://overturemaps-us-west-2/release/{release}/theme=places/type=place/*"


def _latest_from_catalog() -> str:
    response = httpx.get(CATALOG_URL, timeout=10)
    response.raise_for_status()
    return response.json()["latest"]


def current_release(cache_dir: Path, fetch: Callable[[], str] = _latest_from_catalog) -> str:
    """The Overture release to read: PROSPEKTOR_OVERTURE_RELEASE if set, else the catalog's latest.

    The catalog is asked at most once a day. If it cannot be reached, the last release it gave is
    used, and failing that the fallback, so a search never fails because the catalog is down.
    """
    pinned = os.environ.get("PROSPEKTOR_OVERTURE_RELEASE")
    if pinned:
        return pinned
    record = cache_dir / "overture" / "release.json"
    known = json.loads(record.read_text()) if record.exists() else {}
    if known and time.time() - known["checked_at"] < _RELEASE_CHECK_SECONDS:
        return known["release"]
    try:
        latest = fetch()
        # The name goes into an S3 path inside a SQL string, so only the expected shape is accepted.
        if not _RELEASE_RE.fullmatch(latest):
            raise ValueError(f"unexpected release name: {latest!r}")
    except (httpx.HTTPError, KeyError, ValueError):
        return known.get("release", FALLBACK_RELEASE)
    write_atomic(record, json.dumps({"release": latest, "checked_at": time.time()}))
    return latest


def region_cache_path(bbox: BBox, cache_dir: Path, release: str) -> Path:
    key = f"{release}|{bbox.west:.3f}|{bbox.south:.3f}|{bbox.east:.3f}|{bbox.north:.3f}"
    return cache_dir / "overture" / f"{hashlib.sha1(key.encode()).hexdigest()[:16]}.parquet"


def fetch_region(bbox: BBox, cache_dir: Path, release: str) -> Path:
    """Download every place inside the bounding box, unless already cached."""
    path = region_cache_path(bbox, cache_dir, release)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two searches may download the same new region at once; each writes its own file.
    partial = unique_partial(path)
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; SET s3_region='us-west-2';")
    con.execute(
        f"""
        COPY (
            SELECT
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
                bbox.ymin AS lat
            FROM read_parquet('{_SOURCE.format(release=release)}')
            WHERE bbox.xmin BETWEEN {bbox.west} AND {bbox.east}
              AND bbox.ymin BETWEEN {bbox.south} AND {bbox.north}
        ) TO '{partial}' (FORMAT parquet)
        """
    )
    partial.replace(path)
    return path


def category_vocabulary(path: Path) -> set[str]:
    """Every category name that appears in the cached region."""
    rows = duckdb.execute(
        """
        SELECT DISTINCT unnest(hierarchy) FROM read_parquet(?)
        UNION SELECT DISTINCT basic_category FROM read_parquet(?)
        """,
        [str(path), str(path)],
    ).fetchall()
    return {name for (name,) in rows if name}


def columns_of(path: Path) -> set[str]:
    return {row[0] for row in duckdb.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(path)]).fetchall()}


def in_categories(columns: set[str]) -> tuple[str, int]:
    """SQL true for a row in any of the categories, and how many times the list is bound.

    The list is already expanded to descendants. A place is in a category through its hierarchy, its
    basic category or one of its alternates; a file written before alternates were kept has none.
    """
    tests = ["list_has_any(coalesce(hierarchy, []::VARCHAR[]), ?)", "list_contains(?, basic_category)"]
    if "alternates" in columns:
        tests.append("list_has_any(coalesce(alternates, []::VARCHAR[]), ?)")
    return f"({' OR '.join(tests)})", len(tests)


def query_places(path: Path, categories: list[str], min_confidence: float) -> list[dict]:
    """Named, open places in the cached region that belong to any of the categories (already expanded)."""
    matches, times = in_categories(columns_of(path))
    cursor = duckdb.execute(
        f"""
        SELECT * FROM read_parquet(?)
        WHERE name IS NOT NULL
          AND confidence >= ?
          AND coalesce(operating_status, 'open') <> 'permanently_closed'
          AND {matches}
        """,
        [str(path), min_confidence, *[categories] * times],
    )
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]
