import asyncio

from prospektor.core.models import BBox
from prospektor.pipeline import events
from prospektor.pipeline.events import message, parse_event
from prospektor.pipeline.local_ports import StatusEvents

BBOX = BBox(west=151, south=-34, east=152, north=-33)
# The whole of a search with every step on, in the order the local runner emits it.
SEARCH = [
    events.SearchStarted(),
    events.PlanRegion(name="Sydney", lat=-33.87, lng=151.21, bbox=BBOX),
    events.StageStarted(stage="download"),
    events.PlanCategories(categories=["dental_clinic", "orthodontist"]),
    events.PlanSources(used=["overture"]),
    events.DiscoverCompleted(found=812, leads=747, by_source={"overture": 812}),
    events.SearchWarning(code=events.BROWSER_UNAVAILABLE),
    events.StageStarted(stage="crawl", total=735, cached=12),
    events.StageProgress(stage="crawl", done=300, total=735, failed=4),
    events.StageStarted(stage="enrich"),
    events.StageStarted(stage="verify", total=12, cached=3),
    events.SourceSkipped(source=events.VERIFIER, reason="insufficient credits"),
    events.StageCompleted(stage="verify", counts={"looked_up": 10, "cached": 3, "failed": 2}),
    events.StageStarted(stage="score"),
    events.RulesApplied(suppressed_leads=2, suppressed_emails=5, personal_emails=7),
    events.SearchFinished(status="done", summary={"leads": 747}),
]
V1_LINES = [
    "Region: Sydney",
    "Downloading Overture places for this region (first time only, about a minute)...",
    "Categories: dental_clinic, orthodontist",
    "Browser tier unavailable (needs the 'browser' extra and `playwright install chromium`).",
    "Crawling 735 websites (12 already cached)...",
    "  crawled 300/735",
    "Checking email domains...",
    "Verifying 12 email addresses (3 already verified)...",
    "The verifier refused the request (insufficient credits); unverified addresses are marked unknown",
    "Verified 10 addresses, 3 more from cache; 2 lookups failed and are marked unknown",
    "Scoring leads against your ideal customer...",
    "Suppression list removed 2 leads and 5 emails",
    "Left out 7 personal emails (opt-in)",
]


def relay(emitted):
    lines, seen = [], []
    sink = StatusEvents(lines.append, seen.append)
    for event in emitted:
        asyncio.run(sink.emit("local", event))
    return lines, seen


def test_status_lines_are_the_ones_v1_printed():
    lines, seen = relay(SEARCH)
    assert lines == V1_LINES
    # on_event gets everything, including the events v1 had no line for.
    assert seen == SEARCH


def test_every_event_has_a_sentence():
    assert message(events.SearchStarted()) == "Search started"
    assert message(events.PlanSources(used=["overture"], skipped=[{"source": "brreg", "reason": "no release"}])) == (
        "Sources: overture; brreg skipped (no release)"
    )
    assert message(events.DiscoverCompleted(found=812, leads=747)) == "Found 812 places; 747 leads after removing duplicates"
    assert message(events.StageCompleted(stage="verify", counts={"looked_up": 2, "cached": 0})) == (
        "Verified 2 addresses, 0 more from cache"
    )
    assert message(events.StageCompleted(stage="crawl", counts={"ok": 5, "blocked": 1})) == "Finished crawl: 5 ok, 1 blocked"
    assert message(events.StageProgress(stage="enrich", done=3, total=9)) == "  enrich 3/9"
    assert message(events.SourceSkipped(source="brreg", reason="no release")) == "Skipped brreg: no release"
    assert message(events.SearchWarning(code="deadline", detail="The search ran out of time")) == "The search ran out of time"
    assert message(events.SearchCancelling(keep_results=True)) == "Cancelling; keeping the leads found so far"
    assert message(events.SearchFinished(status="partial")) == "Search finished: partial"
    assert all(message(event) for event in SEARCH)


def test_rules_event_says_only_what_happened():
    assert message(events.RulesApplied(personal_emails=1)) == "Left out 1 personal emails (opt-in)"
    assert message(events.RulesApplied(suppressed_emails=1)) == "Suppression list removed 0 leads and 1 emails"
    assert "removed nothing" in message(events.RulesApplied())


def test_events_round_trip_through_type_and_data():
    for event in [*SEARCH, events.Tick(stage="crawl", done=1, total=2)]:
        assert "type" not in event.data
        assert parse_event(event.type, event.data) == event
    assert events.StageStarted(stage="crawl", total=735, cached=12).data == {"stage": "crawl", "total": 735, "cached": 12}
    assert not events.Tick.persisted and events.StageProgress.persisted
