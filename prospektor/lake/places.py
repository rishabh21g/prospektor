"""The pipeline's `Places` port over the lake, the connectors and entity resolution.

Plugs in where `OvertureExtract` is today (`prospektor/pipeline/ports.py`). Candidates come back
already resolved: one lead per business, whose `id` and `source` are the anchor record's.
"""

from collections.abc import Callable, Sequence
from pathlib import Path

from prospektor.core.models import BBox, Lead
from prospektor.discovery import overture
from prospektor.lake import local
from prospektor.lake.layout import Lake
from prospektor.lake.query import LakeReader, Pins
from prospektor.lake.regions import RegionFiles
from prospektor.resolution.config import Thresholds
from prospektor.resolution.lead import to_lead
from prospektor.resolution.models import ResolvedLead
from prospektor.resolution.resolve import resolve
from prospektor.sources.base import BulkConnector
from prospektor.sources.record import PlaceRecord
from prospektor.taxonomy.tree import Taxonomy, load

MANY_SOURCES = "lake"


def encode_pins(pins: Pins) -> str:
    """The releases a search pins, as the one string the port carries: the bare id when there is one source."""
    if len(pins) == 1:
        return next(iter(pins.values()))
    return ";".join(f"{source}={release}" for source, release in sorted(pins.items()))


def decode_pins(release: str, sources: list[str]) -> Pins:
    if "=" not in release:
        if len(sources) != 1:
            raise ValueError(f"release {release!r} names no source, and there are {len(sources)}")
        return {sources[0]: release}
    return dict(part.split("=", 1) for part in release.split(";"))


class LakePlaces:
    """`active` says which release of each enabled bulk source a new search pins (`source_snapshots`).

    `ensure`, in local mode only, extracts a region the lake does not hold yet.
    """

    def __init__(
        self,
        reader: LakeReader,
        active: Callable[[], Pins],
        *,
        ensure: Callable[[BBox, Pins], None] | None = None,
        is_local: Callable[[BBox, Pins], bool] | None = None,
        thresholds: Thresholds | None = None,
        taxonomy: Taxonomy | None = None,
        primary: str | None = None,
        regions: RegionFiles | None = None,
    ):
        self._reader = reader
        self._active = active
        self._ensure = ensure
        self._is_local = is_local
        self._thresholds = thresholds
        self._taxonomy = taxonomy or load()
        # A source read a region at a time from its own files, beside the sources held in the lake.
        self._regions = regions
        sources = sorted(active())
        # The source a bare release id belongs to: what a search pinned while there was only one.
        self._bare = [primary] if primary else sources
        # One source keeps its own name, so a single-source search is stored exactly as before.
        self.source = sources[0] if len(sources) == 1 else MANY_SOURCES

    @classmethod
    def local(cls, home: Path, connector: BulkConnector | None = None) -> "LakePlaces":
        """Local mode: Overture only, extracted per region into `$PROSPEKTOR_HOME/lake/`, release from `discovery/overture.py`."""
        from prospektor.sources.bulk.overture import OvertureConnector

        connector = connector or OvertureConnector()
        lake = Lake.local(home)
        name = connector.spec.name
        version = load().version

        def ensure(bbox: BBox, pins: Pins) -> None:
            local.extract_bbox(connector, connector.release(pins[name]), bbox, lake, taxonomy_version=version)

        return cls(
            LakeReader(lake),
            lambda: {name: overture.current_release(home)},
            ensure=ensure,
            is_local=lambda bbox, pins: local.is_extracted(lake, name, pins[name], bbox),
        )

    @classmethod
    def with_overture(
        cls, lake: Lake, directory: Path, *, also: Sequence[str] = (), connector: BulkConnector | None = None
    ) -> "LakePlaces":
        """Overture read a region at a time from its own files under `directory`, and of each source in
        `also` the newest release that was ingested whole into `lake`. A source nobody has ingested is
        simply not read. The name of Overture's current release is remembered in `directory`.
        """
        from prospektor.sources.bulk.overture import OvertureConnector

        regions = RegionFiles(connector or OvertureConnector(), directory)

        def active() -> Pins:
            pins = {regions.source: overture.current_release(directory)}
            for source in also:
                whole = [release for release in lake.releases(source) if lake.release_info(source, release)]
                if whole:
                    pins[source] = whole[-1]
            return pins

        return cls(LakeReader(lake), active, regions=regions, primary=regions.source)

    def pins(self, release: str) -> Pins:
        """source -> release, from the string `release()` gave."""
        return decode_pins(release, self._bare)

    def release(self) -> str:
        return encode_pins(self._active())

    def is_local(self, bbox: BBox, release: str) -> bool:
        pins = self.pins(release)
        if self._regions is not None and not self._regions.is_local(pins[self._regions.source], bbox):
            return False
        return self._is_local is None or self._is_local(bbox, pins)

    def _split(self, pins: Pins) -> tuple[str | None, Pins]:
        """The release of the region-file source, and the pins of the sources the lake holds."""
        if self._regions is None:
            return None, pins
        return pins.get(self._regions.source), {source: release for source, release in pins.items() if source != self._regions.source}

    def vocabulary(self, bbox: BBox, release: str) -> set[str]:
        """Every canonical category: the same in every region, so a word resolves the same everywhere.

        The plan stage asks this right after it says the area is being fetched, so the region's file
        is fetched here: the search then says so for as long as the download takes.
        """
        if self._regions is not None:
            self._regions.fetch(self.pins(release)[self._regions.source], bbox)
        return self._taxonomy.ids()

    def _prepared(self, bbox: BBox, release: str) -> Pins:
        pins = self.pins(release)
        if self._ensure is not None:
            self._ensure(bbox, pins)
        return pins

    def resolved(
        self,
        bbox: BBox,
        release: str,
        categories: list[str],
        min_confidence: float,
        live: Sequence[PlaceRecord] = (),
    ) -> list[ResolvedLead]:
        """The businesses of the region, with member records and match evidence for `lead_sources`.

        `live` is what a live source returned for this search and this org. It joins the resolution
        and is never written anywhere here: the lake and its files are read, not added to.
        """
        own, pins = self._split(self._prepared(bbox, release))
        wanted = self._taxonomy.expand(categories)
        candidates = self._reader.candidates(pins, bbox, wanted)
        if own is not None and self._regions is not None:
            candidates += self._regions.candidates(own, bbox, wanted)
        candidates += list(live)
        companions = self._reader.companions(pins, bbox, candidates)
        # Alone, the region source is deduplicated among its own candidates, as it always was; its
        # other places are worth reading only when a second source may describe the same business.
        if own is not None and self._regions is not None and (pins or live):
            companions += self._regions.companions(own, bbox, candidates)
        leads = resolve(candidates, companions, self._thresholds)
        # Confidence belongs to the business, not to one record, so the floor applies after resolution.
        return [lead for lead in leads if lead.confidence >= min_confidence]

    def candidates(
        self,
        bbox: BBox,
        release: str,
        categories: list[str],
        min_confidence: float,
        live: Sequence[PlaceRecord] = (),
    ) -> list[Lead]:
        return [to_lead(lead) for lead in self.resolved(bbox, release, categories, min_confidence, live)]

    def place_postcodes(self, bbox: BBox, release: str) -> dict[str, set[str]]:
        own, pins = self._split(self._prepared(bbox, release))
        found = self._reader.place_postcodes(pins, bbox)
        if own is not None and self._regions is not None:
            for place, postcodes in self._regions.place_postcodes(own, bbox).items():
                found.setdefault(place, set()).update(postcodes)
        return found
