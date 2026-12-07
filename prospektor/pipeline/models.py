"""What the stages take and return. Storage is behind the ports; these are plain values."""

from collections import Counter
from typing import Literal

from pydantic import BaseModel

from prospektor.ai.client import AIUsage
from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE
from prospektor.core.models import BBox, Region

DEFAULT_MIN_CONFIDENCE = 0.6
LOCAL_SEARCH_ID = "local"

# How an address got its verification answer. A lookup outranks a failure, which outranks a cache hit.
Origin = Literal["verifier", "failed", "cache"]
_ORIGIN_RANK = {"cache": 0, "failed": 1, "verifier": 2}


class Search(BaseModel, frozen=True):
    """One search request: the id every stage is keyed by, and what was asked for."""

    id: str = LOCAL_SEARCH_ID
    category: str
    region: str
    radius_km: float | None = None
    min_confidence: float = DEFAULT_MIN_CONFIDENCE
    limit: int | None = None
    crawl: bool = True
    include_personal: bool = False
    icp: str | None = None
    offer: str | None = None
    tone: str = DEFAULT_TONE
    score_threshold: int = DEFAULT_THRESHOLD
    verify: bool = False
    only_verified: bool = False  # implies verify
    find_emails: bool = False  # ask the platform's email finder when the crawl left no usable address
    browser: bool = False
    # The sources the request named. One billed to the org runs only when it is named here.
    sources: list[str] | None = None
    # Per named source, the search's own cap: {max_calls?, max_usd?}. It can only lower the org's.
    source_budgets: dict[str, dict[str, float | None]] | None = None

    @property
    def verifies(self) -> bool:
        return self.verify or self.only_verified


class Place(BaseModel):
    """A geocoded place name, as the geocode cache keeps it."""

    name: str
    lat: float
    lng: float
    bbox: BBox


class Plan(BaseModel):
    region: Region
    categories: list[str]
    releases: dict[str, str]  # source name -> the release this search reads, pinned for its whole life

    def release_for(self, source: str) -> str:
        """The pinned release under this name. A plan holds one entry, kept under the name the places
        had when it was made, which may since have changed (a second source became active)."""
        return self.releases.get(source) or next(iter(self.releases.values()))


class Removed(BaseModel):
    """What the suppression and personal-email rules took out."""

    leads: int = 0
    suppressed_emails: int = 0
    personal_emails: int = 0

    def add(self, other: "Removed") -> None:
        self.leads += other.leads
        self.suppressed_emails += other.suppressed_emails
        self.personal_emails += other.personal_emails

    def __bool__(self) -> bool:
        return bool(self.leads or self.suppressed_emails or self.personal_emails)


class ResolveOutcome(BaseModel):
    found: int  # candidates matched, before dedupe
    lead_ids: list[str]  # as the lead store issued them, in confidence order
    emails_before_crawl: int
    phones_before_crawl: int
    removed: Removed


class MergeOutcome(BaseModel):
    crawl_status: str | None = None  # None when the lead has no site to merge
    removed: Removed = Removed()


class EnrichOutcome(BaseModel):
    verification: dict[str, Origin] = {}  # address -> how it was answered
    # The search's own addresses the verifier answered for, a cached answer included: `verified_email`.
    billable_emails: list[str] = []
    verify_skipped_budget: int = 0  # addresses left unverified because the credit pool was used up
    found_emails: list[str] = []  # attached from the finder, verified: `found_email`
    finder_tried: bool = False
    find_skipped_budget: int = 0  # 1 when the finder was not asked for want of credits
    # The customer-key step, per source the organisation's own credential was used for.
    source_values: dict[str, int] = {}  # phones and addresses attached
    source_stopped: dict[str, str] = {}  # why the source answers no further lead of this search
    source_failed: list[str] = []  # the sources that gave this lead no answer; the lead goes on


class Checked(BaseModel):
    """One address's verification answer and where it came from."""

    status: str
    origin: Origin
    verifier: str | None = None  # the verifier that gave a fresh answer


class AiOutcome(BaseModel):
    usage: AIUsage = AIUsage()


class Tally(BaseModel):
    """A search's counters, folded from stage outcomes by whoever runs the stages."""

    found: int = 0
    emails_before_crawl: int = 0
    phones_before_crawl: int = 0
    removed: Removed = Removed()
    crawl_statuses: dict[str, int] = {}  # per site, not per lead
    verification: dict[str, Origin] = {}  # per address, so one shared by two leads counts once
    scored: int = 0
    openers: int = 0
    ai_failed: int = 0
    ai_cost_usd: float = 0.0

    def resolved(self, outcome: ResolveOutcome) -> None:
        self.found = outcome.found
        self.emails_before_crawl = outcome.emails_before_crawl
        self.phones_before_crawl = outcome.phones_before_crawl
        self.removed.add(outcome.removed)

    def crawled(self, statuses: dict[str, str]) -> None:
        self.crawl_statuses = dict(Counter(statuses.values()))

    def merged(self, outcome: MergeOutcome) -> None:
        self.removed.add(outcome.removed)

    def enriched(self, outcome: EnrichOutcome) -> None:
        for address, origin in outcome.verification.items():
            known = self.verification.get(address)
            if known is None or _ORIGIN_RANK[origin] > _ORIGIN_RANK[known]:
                self.verification[address] = origin

    def scored_lead(self, outcome: AiOutcome) -> None:
        self.scored += outcome.usage.done
        self._used(outcome.usage)

    def drafted(self, outcome: AiOutcome) -> None:
        self.openers += outcome.usage.done
        self._used(outcome.usage)

    def _used(self, usage: AIUsage) -> None:
        self.ai_failed += len(usage.failed)
        self.ai_cost_usd += usage.cost_usd

    def verified(self, origin: Origin) -> int:
        return sum(1 for value in self.verification.values() if value == origin)
