"""A `searches` row, and what was counted for it, as the API's `Search`."""

import re
from typing import Any

from sqlalchemy import Row

from prospektor.interfaces.api_v2.schemas.searches import (
    CreditLine,
    Progress,
    RegionOut,
    Search,
    SearchActor,
    SearchCredits,
)
from prospektor.storage.search_reads import Live, StageCount

_ENDED = {"done": "done", "partial": "done", "failed": "failed", "cancelled": "cancelled"}
_SUGGESTIONS = re.compile(r"Did you mean: (.+)\?")
_QUEUED_MESSAGE = "Queued."


def _verifies(row: Row) -> bool:
    return bool(row.params.get("verify") or row.params.get("only_verified"))


def _working_stage(row: Row, stages: dict[str, StageCount]) -> str:
    """The stage a `processing` search shows: the earliest per-lead stage that still has open tasks."""

    def busy(*kinds: str) -> bool:
        return any(stages.get(kind, StageCount()).open for kind in kinds)

    if busy("crawl", "browser", "merge"):
        return "crawling"
    if busy("enrich"):
        return "verifying" if _verifies(row) else "checking_emails"
    if busy("score", "opener"):
        return "scoring"
    return "finishing"


def stage_of(row: Row, stages: dict[str, StageCount]) -> str:
    if row.status == "queued":
        return "queued"
    if row.status in _ENDED:
        return _ENDED[row.status]
    if row.stage == "processing":
        return _working_stage(row, stages)
    return "finishing" if row.stage in ("finalizing", "done") else "discovering"


def _ended_counters(row: Row) -> dict[str, int | None]:
    """An ended search keeps its numbers in the summary; its task rows are purged after a week."""
    summary: dict[str, Any] = row.summary or {}
    crawled = sum((summary.get("crawl_statuses") or {}).values()) if "crawl_statuses" in summary else None
    checked = [summary.get(name) for name in ("verified", "verified_cached", "verify_failed")]
    verified = sum(value or 0 for value in checked) if _verifies(row) and any(v is not None for v in checked) else None
    scored = summary.get("scored") if row.params.get("icp") else None
    return {
        "leads": row.lead_count if row.found_count is not None else None,
        "with_website": summary.get("with_website"),
        "with_email": summary.get("with_email"),
        "with_phone": summary.get("with_phone"),
        "crawl_total": crawled,
        "crawl_done": crawled,
        "verify_total": verified,
        "verify_done": verified,
        "score_total": scored,
        "score_done": scored,
    }


def _open_counters(row: Row, live: Live) -> dict[str, int | None]:
    def stage(kind: str, asked: bool) -> tuple[int | None, int | None]:
        counted = live.stages.get(kind)
        return (counted.total, counted.done) if asked and counted else (None, None)

    crawl_total, crawl_done = stage("crawl", True)
    verify_total, verify_done = stage("enrich", _verifies(row))
    score_total, score_done = stage("score", bool(row.params.get("icp")))
    stored = live.leads if row.found_count is not None else None
    return {
        "leads": stored.leads if stored else None,
        "with_website": stored.with_website if stored else None,
        "with_email": stored.with_email if stored else None,
        "with_phone": stored.with_phone if stored else None,
        "crawl_total": crawl_total,
        "crawl_done": crawl_done,
        "crawl_cached": live.crawl_cached,
        "verify_total": verify_total,
        "verify_done": verify_done,
        "score_total": score_total,
        "score_done": score_done,
    }


def progress_of(row: Row, live: Live | None) -> Progress:
    live = live or Live()
    counters = _ended_counters(row) if row.status in _ENDED else _open_counters(row, live)
    return Progress(
        stage=stage_of(row, live.stages),
        message=live.message or (_QUEUED_MESSAGE if row.status == "queued" else ""),
        discovered=row.found_count,
        **counters,
    )


def credits_of(row: Row) -> SearchCredits:
    lines = (row.credits_breakdown or {}).get("lines")
    return SearchCredits(
        reserved=row.credits_reserved,
        claimed=row.credits_claimed,
        spent=row.credits_spent,
        breakdown=[CreditLine(**line) for line in lines] if lines is not None else None,
    )


def _region(row: Row) -> RegionOut | None:
    if row.region_name is None or row.bbox_west is None:
        return None
    return RegionOut(
        name=row.region_name,
        lat=row.center_lat,
        lng=row.center_lng,
        radius_km=row.radius_km,
        bbox=[row.bbox_west, row.bbox_south, row.bbox_east, row.bbox_north],
    )


def _created_by(row: Row) -> SearchActor:
    if row.api_key_id:
        return SearchActor(type="api_key", id=row.api_key_id)
    if row.created_by_user_id:
        return SearchActor(type="user", id=row.created_by_user_id)
    # Submitted outside the API (`prospektor-admin`, the import), or its creator was deleted.
    return SearchActor(type="system")


def params_of(row: Row) -> dict[str, Any]:
    """The request as the search ran it: the stored `limit` is the one the reservation pays for."""
    return row.params | {"category": row.category_query, "region": row.region_query, "limit": row.lead_limit}


def suggestions_of(row: Row) -> list[str]:
    """The worker stores only the sentence; the category names are read back out of it."""
    if row.error_code != "unknown_category" or not row.error_message:
        return []
    found = _SUGGESTIONS.search(row.error_message)
    return [name.strip() for name in found.group(1).split(",")] if found else []


def search_of(row: Row, live: Live | None = None) -> Search:
    return Search(
        id=row.id,
        status=row.status,
        partial=row.status == "partial",
        name=row.params.get("name"),
        params=params_of(row),
        created_by=_created_by(row),
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        region=_region(row),
        progress=progress_of(row, live),
        summary=row.summary,
        # A user's own cancel is not an error to show.
        error=row.error_message,
        error_code=row.error_code,
        suggestions=suggestions_of(row),
        credits=credits_of(row),
    )
