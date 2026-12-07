"""The two connector kinds and what each exposes."""

from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel

from prospektor.core.models import BBox
from prospektor.sources.budget import Budget
from prospektor.sources.record import PlaceRecord
from prospektor.sources.spec import SourceSpec


class Release(BaseModel, frozen=True):
    id: str  # the source's own release id; a date when it has none
    published_on: date
    location: str  # URL or object-store prefix


class Country(BaseModel, frozen=True):
    code: str  # ISO 3166-1 alpha-2
    # Where the country lies, when known: lets a connector skip the rest of a worldwide file.
    bbox: BBox | None = None


Scope = Country | BBox


class ExtractStats(BaseModel):
    """What one extract kept and dropped. `validate` compares it with the previous release's."""

    rows: int = 0
    dropped_no_country: int = 0
    dropped_no_name: int = 0
    dropped_other_country: int = 0
    with_website: int = 0
    with_phone: int = 0
    with_email: int = 0
    without_category: int = 0
    unmapped_categories: dict[str, int] = {}  # source category -> row count

    def add(self, other: "ExtractStats") -> "ExtractStats":
        merged = {
            name: getattr(self, name) + getattr(other, name)
            for name in type(self).model_fields
            if name != "unmapped_categories"
        }
        unmapped = dict(self.unmapped_categories)
        for category, count in other.unmapped_categories.items():
            unmapped[category] = unmapped.get(category, 0) + count
        return ExtractStats(**merged, unmapped_categories=unmapped)

    def share(self, name: str) -> float:
        return getattr(self, name) / self.rows if self.rows else 0.0


@dataclass
class Dropped:
    """Rows a connector could not turn into records, counted while it reads."""

    no_country: int = 0
    no_name: int = 0


@runtime_checkable
class BulkConnector(Protocol):
    """A source published as releases. Its records are written to the lake by `prospektor.lake.ingest`."""

    spec: SourceSpec

    def list_releases(self) -> list[Release]:
        """Newest first, read from the source: never a constant in code or configuration."""
        ...

    def records(self, release: Release, scope: Scope, work_dir: Path, dropped: Dropped) -> Iterator[PlaceRecord]:
        """Every record of the release inside the scope, normalised. Blocking; may download into work_dir.

        Calling it again with the same work_dir reuses what was already downloaded.
        """
        ...

    def validate(self, stats: ExtractStats, previous: ExtractStats | None) -> list[str]:
        """Reasons not to promote this release. Empty means promote."""
        ...


class PlaceQuery(BaseModel):
    bbox: BBox
    center: tuple[float, float] | None = None
    radius_km: float | None = None
    category_ids: list[str] = []
    countries: list[str] = []
    limit: int | None = None
    # How many places the open sources hold for this query, when known: what a cost estimate starts from.
    expected_places: int | None = None


class CostEstimate(BaseModel):
    requests_min: int
    requests_max: int
    usd_min: Any | None = None
    usd_max: Any | None = None
    note: str | None = None  # what the user should know about the estimate, such as passes cut


class DiscoveryPage(BaseModel):
    records: list[PlaceRecord]  # one page or tile, already normalised
    resume_token: str | None  # None on the last page


@dataclass
class CallContext:
    org_id: str
    search_id: str
    budget: Budget
    deadline: datetime
    http: httpx.AsyncClient
    credential: str | None = field(default=None, repr=False)  # decrypted in worker memory only
    emit: Callable[[str], None] = lambda message: None


@runtime_checkable
class LiveConnector(Protocol):
    """A source called at search time. It implements only the methods its capabilities name."""

    spec: SourceSpec

    async def check(self, credential: str) -> None:
        """Raises SourceRejected when the credential cannot be used."""
        ...

    def estimate(self, query: PlaceQuery) -> CostEstimate: ...

    def search(
        self, query: PlaceQuery, ctx: CallContext, resume_token: str | None = None
    ) -> AsyncIterator[DiscoveryPage]:
        """One page per paid request or tile. Given the last stored token, continues after that page."""
        ...

    async def enrich(self, lead: Any, ctx: CallContext) -> Any:
        """`sources.enrichment`: a `LeadView` in, an `Enrichment` out, or None when the source knows nothing."""
        ...

    async def aclose(self) -> None: ...


def share_drop(stats: ExtractStats, previous: ExtractStats, name: str) -> float:
    """How many percentage points the share of rows with this field fell since the previous release."""
    return (previous.share(name) - stats.share(name)) * 100


def standard_reasons(
    stats: ExtractStats,
    previous: ExtractStats | None,
    *,
    max_contact_drop_points: float = 10.0,
    max_uncategorised_rise_points: float = 5.0,
) -> list[str]:
    """The checks every bulk source shares (thresholds are ESTIMATEs)."""
    reasons = []
    if stats.rows == 0:
        reasons.append("the extract is empty")
    if previous is None or previous.rows == 0 or stats.rows == 0:
        return reasons
    for name in ("with_website", "with_phone", "with_email"):
        drop = share_drop(stats, previous, name)
        if drop > max_contact_drop_points:
            reasons.append(f"share of rows {name.replace('_', ' ')} fell by {drop:.1f} points")
    rise = -share_drop(stats, previous, "without_category")
    if rise > max_uncategorised_rise_points:
        reasons.append(f"share of rows with no canonical category rose by {rise:.1f} points")
    return reasons
