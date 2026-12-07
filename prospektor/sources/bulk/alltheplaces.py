"""AllThePlaces: brands' own store locators, published weekly.

A build is one zip of a GeoJSON file per spider. The archive is downloaded and split by country
once per release; each country's records are then read from its own file. The split is written
compressed: the build of 2026-09-26 (2.6 GB, 243 countries) is 24 GB as plain text.
"""

import gzip
import json
import zipfile
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import IO, Any

import httpx
import phonenumbers

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial, write_atomic
from prospektor.core.models import BBox
from prospektor.lake.locks import FileLocks
from prospektor.sources.base import Country, Dropped, ExtractStats, Release, Scope, standard_reasons
from prospektor.sources.bulk import normalise
from prospektor.sources.errors import SourceError
from prospektor.sources.record import Address, PlaceRecord
from prospektor.sources.spec import Capability, Licence, Provides, SourceSpec
from prospektor.taxonomy.mapping import load_mapping

HISTORY_URL = "https://data.alltheplaces.xyz/runs/history.json"

SPEC = SourceSpec(
    name="alltheplaces",
    kind="bulk",
    capabilities=frozenset({Capability.DISCOVER}),
    provides=frozenset(
        {Provides.PHONE, Provides.WEBSITE, Provides.EMAIL, Provides.COORDINATES, Provides.BRAND, Provides.CLOSURE}
    ),
    licence=Licence(name="CC0-1.0", url="https://www.alltheplaces.xyz/", attribution=None),
    data_scope="shared",
    default_enabled=True,
    verified=False,
)

# The OSM keys that carry a feature's category (`top_level_tags` in the project's locations/categories.py).
CATEGORY_KEYS = (
    "aeroway", "amenity", "barrier", "cemetery", "club", "craft", "dark_store", "education", "emergency",
    "healthcare", "highway", "historic", "landuse", "leisure", "man_made", "natural", "office", "power",
    "public_transport", "railway", "shop", "telecom", "tourism", "traffic_calming", "tunnel", "waterway",
)  # fmt: skip
_COUNTRIES = phonenumbers.SUPPORTED_REGIONS
_SPLIT_DONE = "_split.json"
_SPLIT_SUFFIX = ".ndjson.gz"


def _fetch_history() -> list[dict[str, Any]]:
    response = httpx.get(HISTORY_URL, timeout=30)
    response.raise_for_status()
    return response.json()


def _download(url: str, target: Path) -> None:
    with httpx.stream("GET", url, timeout=60, follow_redirects=True) as response:
        response.raise_for_status()
        with open(target, "wb") as handle:
            for block in response.iter_bytes(1 << 20):
                handle.write(block)


def _features(member: IO[bytes]) -> Iterator[dict[str, Any]]:
    """A spider's file is a FeatureCollection written one feature per line, each ending in a comma."""
    for raw in member:
        line = raw.strip().rstrip(b",")
        if not line.startswith(b"{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue  # the collection's opening line, which is closed on the last one
        if parsed.get("type") == "Feature":
            yield parsed
        else:
            # The whole collection on one line: the format document allows it.
            yield from parsed.get("features") or []


def country_of(properties: dict[str, Any]) -> str | None:
    """`addr:country`, else the country a spider is named for (`chilis_kw`)."""
    country = str(properties.get("addr:country") or "").strip().upper()
    if country in _COUNTRIES:
        return country
    suffix = str(properties.get("@spider") or "").rpartition("_")[2].upper()
    return suffix if len(suffix) == 2 and suffix in _COUNTRIES else None


def _closure(end_date: Any, built_on: date) -> tuple[str, date | None]:
    if not end_date:
        return "open", None
    closed_on = normalise.parse_date(end_date)
    if closed_on is None:
        return "permanently_closed", None  # `end_date=yes`: closed, date unknown
    return ("permanently_closed", closed_on) if closed_on <= built_on else ("open", None)


class AllThePlacesConnector:
    spec = SPEC

    def __init__(
        self,
        fetch_history: Callable[[], list[dict[str, Any]]] = _fetch_history,
        download: Callable[[str, Path], None] = _download,
    ):
        self._fetch_history = fetch_history
        self._download = download

    def list_releases(self) -> list[Release]:
        """Finished builds, newest first. The history lists oldest first; early entries have no archive."""
        try:
            runs = [run for run in self._fetch_history() if run.get("output_url")]
            return [
                Release(id=run["run_id"], published_on=date.fromisoformat(run["run_id"][:10]), location=run["output_url"])
                for run in reversed(runs)
            ]
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as error:
            raise SourceError(f"the AllThePlaces build history could not be read: {type(error).__name__}") from error

    def _split(self, release: Release, work_dir: Path) -> Path:
        """The build as one raw file per country, made once however many countries are read at the same time."""
        split = work_dir / f"alltheplaces-{release.id}"
        with FileLocks(work_dir)(f"alltheplaces-{release.id}"):
            if (split / _SPLIT_DONE).exists():
                return split
            archive = work_dir / f"alltheplaces-{release.id}.zip"
            if not archive.exists():
                work_dir.mkdir(parents=True, exist_ok=True)
                clear_dead_partials(work_dir, f"{archive.name}.")
                partial, alive = claim_partial(archive)
                try:
                    self._download(release.location, partial)
                    partial.replace(archive)
                except httpx.HTTPError as error:
                    raise SourceError(f"alltheplaces {release.id}: {type(error).__name__}") from error
                finally:
                    partial.unlink(missing_ok=True)
                    release_partial(alive)
            split.mkdir(parents=True, exist_ok=True)
            handles: dict[str, IO[str]] = {}
            unplaced = 0
            try:
                with zipfile.ZipFile(archive) as bundle:
                    for name in sorted(bundle.namelist()):
                        if not name.endswith(".geojson"):
                            continue
                        with bundle.open(name) as member:
                            for feature in _features(member):
                                country = country_of(feature.get("properties") or {})
                                if country is None:
                                    unplaced += 1
                                    continue
                                if country not in handles:
                                    handles[country] = gzip.open(
                                        split / f"{country}{_SPLIT_SUFFIX}", "wt", encoding="utf-8", compresslevel=1
                                    )
                                handles[country].write(json.dumps(feature, ensure_ascii=False) + "\n")
            except zipfile.BadZipFile as error:
                archive.unlink(missing_ok=True)
                raise SourceError(f"alltheplaces {release.id}: the archive is not a zip") from error
            finally:
                for handle in handles.values():
                    handle.close()
            write_atomic(split / _SPLIT_DONE, json.dumps({"countries": sorted(handles), "no_country": unplaced}))
            archive.unlink()
            return split

    def countries(self, release: Release, work_dir: Path) -> list[str]:
        """The countries a build has features for, so an ingest need not be told."""
        return json.loads((self._split(release, work_dir) / _SPLIT_DONE).read_text())["countries"]

    def unplaced(self, release: Release, work_dir: Path) -> int:
        """Features of the whole build that name no country; no partition's count includes them."""
        return json.loads((self._split(release, work_dir) / _SPLIT_DONE).read_text())["no_country"]

    def records(self, release: Release, scope: Scope, work_dir: Path, dropped: Dropped) -> Iterator[PlaceRecord]:
        split = self._split(release, work_dir)
        if isinstance(scope, Country):
            files = [split / f"{scope.code}{_SPLIT_SUFFIX}"]
        else:
            files = sorted(split.glob(f"*{_SPLIT_SUFFIX}"))
        for path in files:
            if not path.exists():
                continue
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                for line in handle:
                    record = self.normalise(json.loads(line), release.id, dropped)
                    if record is not None and (isinstance(scope, Country) or _inside(record, scope)):
                        yield record

    def normalise(self, feature: dict[str, Any], release: str, dropped: Dropped | None = None) -> PlaceRecord | None:
        dropped = dropped if dropped is not None else Dropped()
        tags = feature.get("properties") or {}
        built_on = date.fromisoformat(release[:10])
        country = country_of(tags)
        if country is None:
            dropped.no_country += 1
            return None
        brand, branch = tags.get("brand"), tags.get("branch")
        name = (tags.get("name") or " ".join(part for part in (brand, branch) if part)).strip()
        point = (feature.get("geometry") or {}).get("coordinates") or []
        located = len(point) >= 2 and point[0] is not None and point[1] is not None
        postcode = tags.get("addr:postcode")
        # A feature with neither a pin nor a postcode cannot be told from its sibling branches.
        if not name or not (located or postcode):
            dropped.no_name += 1
            return None
        spider, ref = tags.get("@spider"), tags.get("ref")
        categories = [f"{key}={tags[key]}" for key in CATEGORY_KEYS if tags.get(key)]
        status, closed_on = _closure(tags.get("end_date"), built_on)
        page = {"page_url": tags.get("@source_uri")}
        socials = [str(value) for key, value in sorted(tags.items()) if key.startswith("contact:") and value]
        return PlaceRecord(
            source="alltheplaces",
            source_record_id=str(feature.get("id") or f"{spider}:{ref}"),
            release=release,
            fetched_at=built_on,
            name=name,
            alt_names=normalise.unique([tags.get("operator")]),
            brand=brand,
            brand_wikidata=tags.get("brand:wikidata"),
            branch=branch,
            source_categories=categories,
            category_ids=load_mapping("alltheplaces").canonical(categories),
            address=Address(
                freeform=tags.get("addr:full") or tags.get("addr:street_address"),
                street=tags.get("addr:street"),
                house_number=tags.get("addr:housenumber"),
                locality=tags.get("addr:city"),
                region=tags.get("addr:state"),
                postcode=postcode,
                country=country,
            ),
            lat=round(float(point[1]), 6) if located else None,
            lng=round(float(point[0]), 6) if located else None,
            geo_precision="point" if located else "postcode",
            websites=normalise.websites([tags.get("website")], "alltheplaces", built_on, **page),
            phones=normalise.phones(normalise.split_values(tags.get("phone")), country, "alltheplaces", built_on, **page),
            emails=normalise.emails(normalise.split_values(tags.get("email")), "alltheplaces", built_on, **page),
            socials=socials,
            operating_status=status,
            closed_on=closed_on,
            source_updated_on=built_on,
            source_dataset=spider,
            source_ref=str(ref) if ref is not None else None,
            data_scope="shared",
        )

    def validate(self, stats: ExtractStats, previous: ExtractStats | None) -> list[str]:
        return standard_reasons(stats, previous)


def _inside(record: PlaceRecord, bbox: BBox) -> bool:
    if record.lat is None or record.lng is None:
        return False
    return bbox.west <= record.lng <= bbox.east and bbox.south <= record.lat <= bbox.north
