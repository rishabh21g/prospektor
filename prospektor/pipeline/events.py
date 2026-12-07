"""Typed progress events, and the sentence each one reads as.

Consumers switch on `type` and read `data`; the sentence is for people and is not a contract.
"""

from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, Field, TypeAdapter

from prospektor.core.models import BBox

BROWSER_UNAVAILABLE = "browser_unavailable"
VERIFIER = "millionverifier"
VERIFIERS = frozenset({VERIFIER, "zerobounce", "neverbounce"})


class Event(BaseModel):
    type: str
    persisted: ClassVar[bool] = True  # False for events that only travel over the live channel

    @property
    def data(self) -> dict:
        return self.model_dump(mode="json", exclude={"type"})


class SearchStarted(Event):
    type: Literal["search.started"] = "search.started"


class PlanRegion(Event):
    type: Literal["plan.region"] = "plan.region"
    name: str
    lat: float
    lng: float
    bbox: BBox
    countries: list[str] = []


class PlanCategories(Event):
    type: Literal["plan.categories"] = "plan.categories"
    categories: list[str]


class SkippedSource(BaseModel):
    source: str
    reason: str


class PlanSources(Event):
    type: Literal["plan.sources"] = "plan.sources"
    used: list[str]
    skipped: list[SkippedSource] = []


class DiscoverCompleted(Event):
    type: Literal["discover.completed"] = "discover.completed"
    found: int
    leads: int
    by_source: dict[str, int] = {}


class RulesApplied(Event):
    type: Literal["rules.applied"] = "rules.applied"
    suppressed_leads: int = 0
    suppressed_emails: int = 0
    personal_emails: int = 0


class StageStarted(Event):
    """stage is download | crawl | enrich | verify | score, or a stage name of the search's stage graph."""

    type: Literal["stage.started"] = "stage.started"
    stage: str
    total: int | None = None
    cached: int | None = None


class StageProgress(Event):
    type: Literal["stage.progress"] = "stage.progress"
    stage: str
    done: int
    total: int
    failed: int = 0


class StageCompleted(Event):
    type: Literal["stage.completed"] = "stage.completed"
    stage: str
    counts: dict[str, int] = {}


class SourceSkipped(Event):
    type: Literal["source.skipped"] = "source.skipped"
    source: str
    reason: str


class SearchWarning(Event):
    type: Literal["search.warning"] = "search.warning"
    code: str
    detail: str | None = None


class SearchCancelling(Event):
    type: Literal["search.cancelling"] = "search.cancelling"
    keep_results: bool


class SearchFinished(Event):
    type: Literal["search.finished"] = "search.finished"
    status: str
    summary: dict = {}


class Tick(Event):
    type: Literal["tick"] = "tick"
    persisted: ClassVar[bool] = False
    stage: str
    done: int
    total: int


AnyEvent = Annotated[
    SearchStarted
    | PlanRegion
    | PlanCategories
    | PlanSources
    | DiscoverCompleted
    | RulesApplied
    | StageStarted
    | StageProgress
    | StageCompleted
    | SourceSkipped
    | SearchWarning
    | SearchCancelling
    | SearchFinished
    | Tick,
    Field(discriminator="type"),
]
_ANY_EVENT = TypeAdapter(AnyEvent)


def parse_event(type: str, data: dict) -> Event:
    """The typed event for a stored (type, data) pair."""
    return _ANY_EVENT.validate_python({**data, "type": type})


_STARTED = {
    "download": "Downloading Overture places for this region (first time only, about a minute)...",
    "enrich": "Checking email domains...",
    "score": "Scoring leads against your ideal customer...",
}
_WARNINGS = {
    BROWSER_UNAVAILABLE: "Browser tier unavailable (needs the 'browser' extra and `playwright install chromium`).",
}


def _rules(event: RulesApplied) -> str:
    lines = []
    if event.suppressed_leads or event.suppressed_emails:
        lines.append(
            f"Suppression list removed {event.suppressed_leads} leads and {event.suppressed_emails} emails"
        )
    if event.personal_emails:
        lines.append(f"Left out {event.personal_emails} personal emails (opt-in)")
    return "\n".join(lines) or "The suppression and personal-email rules removed nothing"


def _started(event: StageStarted) -> str:
    if event.stage == "crawl" and event.total is not None:
        return f"Crawling {event.total} websites ({event.cached or 0} already cached)..."
    if event.stage == "verify" and event.total is not None:
        return f"Verifying {event.total} email addresses ({event.cached or 0} already verified)..."
    return _STARTED.get(event.stage, f"Starting {event.stage}...")


def _progress(event: StageProgress) -> str:
    if event.stage == "crawl":
        return f"  crawled {event.done}/{event.total}"
    return f"  {event.stage} {event.done}/{event.total}"


def _completed(event: StageCompleted) -> str:
    counts = event.counts
    if event.stage == "verify":
        failed = counts.get("failed", 0)
        return f"Verified {counts.get('looked_up', 0)} addresses, {counts.get('cached', 0)} more from cache" + (
            f"; {failed} lookups failed and are marked unknown" if failed else ""
        )
    detail = ", ".join(f"{count} {name}" for name, count in counts.items())
    return f"Finished {event.stage}" + (f": {detail}" if detail else "")


def _skipped(event: SourceSkipped) -> str:
    if event.source in VERIFIERS:
        return f"The verifier refused the request ({event.reason}); unverified addresses are marked unknown"
    return f"Skipped {event.source}: {event.reason}"


def _sources(event: PlanSources) -> str:
    skipped = "; ".join(f"{entry.source} skipped ({entry.reason})" for entry in event.skipped)
    return f"Sources: {', '.join(event.used) or 'none'}" + (f"; {skipped}" if skipped else "")


def message(event: Event) -> str:
    """The sentence shown for an event. Several lines when one event carries several facts."""
    match event:
        case SearchStarted():
            return "Search started"
        case PlanRegion():
            return f"Region: {event.name}"
        case PlanCategories():
            return f"Categories: {', '.join(event.categories)}"
        case PlanSources():
            return _sources(event)
        case DiscoverCompleted():
            return f"Found {event.found} places; {event.leads} leads after removing duplicates"
        case RulesApplied():
            return _rules(event)
        case StageStarted():
            return _started(event)
        case StageProgress():
            return _progress(event)
        case StageCompleted():
            return _completed(event)
        case SourceSkipped():
            return _skipped(event)
        case SearchWarning():
            return _WARNINGS.get(event.code) or event.detail or event.code
        case SearchCancelling():
            return "Cancelling; " + ("keeping the leads found so far" if event.keep_results else "discarding the leads")
        case SearchFinished():
            return f"Search finished: {event.status}"
        case Tick():
            return f"{event.stage} {event.done}/{event.total}"
    return event.type
