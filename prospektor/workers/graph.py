"""The stage graph of a search: which task rows follow a finished one.

Pure functions. Per-lead rows are born `pending` and search-level rows `queued` (`NewTask`).
The stages are plan, resolve, crawl, merge, enrich, score, opener and finalize.
"""

from collections.abc import Sequence

from pydantic import BaseModel

from prospektor.pipeline.models import Search
from prospektor.sources.enrichment import named as enrich_sources
from prospektor.storage.protocol import FINALIZE, TaskKey, stage_kind
from prospektor.storage.task_store import NewTask

# Every domain's first URL is released before any domain's second.
_RANK_STRIDE = 100_000


class LeadFacts(BaseModel, frozen=True):
    """What the graph needs to know about a stored lead, in position order."""

    lead_id: str
    website: str | None = None  # None when the lead has no crawlable site
    domain: str | None = None
    has_emails: bool = False
    cached: bool = False  # its site has a fresh `site_cache` row
    searchable: bool = False  # it has no website of any kind and one may be searched for


def discover_task(search_id: str, source: str, page: int) -> NewTask:
    """One page of a live discovery source. The page before it holds the resume token it starts from."""
    return NewTask(search_id=search_id, stage=f"discover:{source}:{page}")


def resolve_task(search_id: str) -> NewTask:
    return NewTask(search_id=search_id, stage="resolve")


def after_plan(search_id: str, live: Sequence[str] = ()) -> list[NewTask]:
    """`live` is the live discovery sources the request named, in the order they run: one after the
    other, each to its last page, and `resolve` after the last, so one resolution sees every record."""
    return [discover_task(search_id, live[0], 0)] if live else [resolve_task(search_id)]


def after_discover(search_id: str, live: Sequence[str], source: str, page: int, *, more: bool) -> list[NewTask]:
    """The source's next page, or the first page of the next source, or `resolve`."""
    if more:
        return [discover_task(search_id, source, page + 1)]
    later = list(live)[list(live).index(source) + 1 :] if source in live else []
    return [discover_task(search_id, later[0], 0)] if later else [resolve_task(search_id)]


def _without_site(search: Search, lead_id: str, has_emails: bool) -> list[NewTask]:
    """A lead with nothing (more) to fetch: enrich its emails, else score it, else it is complete."""
    # A crawled lead with no address still has an `enrich` when the finder was asked for.
    # So does any lead of a search that named one of the organisation's own enrichment sources.
    asked = (search.find_emails and search.crawl) or bool(enrich_sources(search.sources))
    if (has_emails and (search.crawl or search.verifies)) or asked:
        return [NewTask(search_id=search.id, stage="enrich", lead_id=lead_id)]
    if search.icp:
        return [NewTask(search_id=search.id, stage="score", lead_id=lead_id)]
    return []


def merge_task(search_id: str, lead_id: str, *, crawl_failed: bool = False, release_order: int = 0) -> NewTask:
    return NewTask(
        search_id=search_id,
        stage="merge",
        lead_id=lead_id,
        release_order=release_order,
        input={"crawl_failed": crawl_failed},
    )


def _crawl_task(search: Search, lead_id: str, url: str, domain: str, release_order: int = 0) -> NewTask:
    return NewTask(
        search_id=search.id,
        stage="crawl",
        lead_id=lead_id,
        release_order=release_order,
        input={"url": url, "domain": domain, "need_text": bool(search.icp)},
    )


def after_resolve(search: Search, leads: Sequence[LeadFacts], *, site_lookups: int = 0) -> list[NewTask]:
    """The first task of every lead.

    A site is crawled once per search however many leads share its URL: the first lead on a URL
    owns the crawl, and its merge creates the merges of the others (`after_merge`, `followers`).
    `site_lookups` is how many leads without a website may be given a `website` task, in position
    order; 0, the stage being off, leaves every lead exactly where it was before the stage existed.
    """
    tasks: list[NewTask] = []
    seen_urls: set[str] = set()
    urls_per_domain: dict[str, int] = {}
    for position, lead in enumerate(leads):
        if search.crawl and lead.searchable and not lead.website and site_lookups > 0:
            site_lookups -= 1
            tasks.append(NewTask(search_id=search.id, stage="website", lead_id=lead.lead_id, release_order=position))
        elif not (search.crawl and lead.website):
            tasks += _without_site(search, lead.lead_id, lead.has_emails)
        elif lead.cached:
            tasks.append(merge_task(search.id, lead.lead_id, release_order=position))
        elif lead.website not in seen_urls:
            seen_urls.add(lead.website)
            domain = lead.domain or lead.website
            rank = urls_per_domain.get(domain, 0)
            urls_per_domain[domain] = rank + 1
            tasks.append(_crawl_task(search, lead.lead_id, lead.website, domain, rank * _RANK_STRIDE + position))
    return tasks


def after_website(
    search: Search, lead_id: str, *, has_emails: bool, url: str | None = None, domain: str | None = None
) -> list[NewTask]:
    """The crawl of the site that was found, or what the lead would have had with no `website` task."""
    if url:
        return [_crawl_task(search, lead_id, url, domain or url)]
    return _without_site(search, lead_id, has_emails)


def after_crawl(search_id: str, lead_id: str, *, crawl_failed: bool) -> list[NewTask]:
    return [merge_task(search_id, lead_id, crawl_failed=crawl_failed)]


def after_merge(
    search: Search, lead_id: str, *, has_emails: bool, crawl_failed: bool = False, followers: Sequence[str] = ()
) -> list[NewTask]:
    """`followers` are the other leads on this lead's URL that have no task yet."""
    shared = [merge_task(search.id, follower, crawl_failed=crawl_failed) for follower in followers]
    return [*_without_site(search, lead_id, has_emails), *shared]


def after_enrich(search: Search, lead_id: str) -> list[NewTask]:
    return [NewTask(search_id=search.id, stage="score", lead_id=lead_id)] if search.icp else []


def after_score(search: Search, lead_id: str, *, icp_score: int | None) -> list[NewTask]:
    if icp_score is None or icp_score < search.score_threshold:
        return []
    return [NewTask(search_id=search.id, stage="opener", lead_id=lead_id)]


def failure_successors(key: TaskKey) -> Sequence[NewTask]:
    """The rows a task that failed for good still warrants: a per-lead failure never fails the search.

    It has only the key, so the successor is created whether or not the search asked for it; a
    handler whose stage was not asked for completes without doing anything.
    """
    search_id, lead_id = key.search_id, key.lead_id
    match stage_kind(key.stage):
        case "plan" | "resolve":
            # finalize ends the search as failed, with this task's error.
            return [NewTask(search_id=search_id, stage=FINALIZE)]
        case "discover":
            # A live source that keeps failing never fails the search: resolve goes on with what is stored.
            return [resolve_task(search_id)]
        case "crawl":
            return after_crawl(search_id, lead_id, crawl_failed=True)
        case "website":
            # merge does nothing for a lead with no site and goes on to what it would have had.
            return [merge_task(search_id, lead_id)]
        case "merge":
            return [NewTask(search_id=search_id, stage="enrich", lead_id=lead_id)]
        case "enrich":
            return [NewTask(search_id=search_id, stage="score", lead_id=lead_id)]
    return []
