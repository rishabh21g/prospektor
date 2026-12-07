"""find_leads: one search, run in this process by the local runner over the pipeline stages."""

import os
from collections.abc import Callable
from pathlib import Path

from prospektor.ai.client import make_client
from prospektor.ai.icp import score_leads
from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE, suggest_outreach
from prospektor.core.models import SearchResult
from prospektor.crawl.enrich import has_mx
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.site import crawl_site
from prospektor.pipeline.events import Event
from prospektor.pipeline.local import CRAWL_DELAY, Parts, run_local
from prospektor.pipeline.local_ports import place_postcodes as _place_postcodes
from prospektor.pipeline.models import DEFAULT_MIN_CONFIDENCE, Search
from prospektor.verify.chain import make_verifier

__all__ = ["DEFAULT_MIN_CONFIDENCE", "find_leads", "prospektor_home"]


def prospektor_home() -> Path:
    return Path(os.environ.get("PROSPEKTOR_HOME", Path.home() / ".prospektor"))


def find_leads(
    category: str,
    region: str,
    radius_km: float | None = None,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    limit: int | None = None,
    crawl: bool = True,
    home: Path | None = None,
    on_status: Callable[[str], None] = lambda message: None,
    include_personal: bool = False,
    icp: str | None = None,
    offer: str | None = None,
    tone: str = DEFAULT_TONE,
    score_threshold: int = DEFAULT_THRESHOLD,
    verify: bool = False,
    only_verified: bool = False,
    browser: bool = False,
    on_event: Callable[[Event], None] | None = None,
    find_emails: bool = True,
) -> SearchResult:
    """With an icp, each lead is scored against it and the best fits get an outreach opener.

    verify asks the email verifier about every address and records its answer; only_verified
    (which implies verify) then keeps just the addresses it accepted. find_emails asks the email
    finders whose keys are set (PROSPEKTOR_EMAIL_FINDERS) for a lead the crawl left without an address. on_status gets a sentence
    per step; on_event gets the typed event behind each sentence, and the ones with no sentence.
    """
    search = Search(
        category=category,
        region=region,
        radius_km=radius_km,
        min_confidence=min_confidence,
        limit=limit,
        crawl=crawl,
        include_personal=include_personal,
        icp=icp or None,
        offer=offer,
        tone=tone,
        score_threshold=score_threshold,
        verify=verify,
        only_verified=only_verified,
        browser=browser,
        find_emails=find_emails,
    )
    # Looked up here, at call time, so each name can be replaced on this module.
    parts = Parts(
        make_client=make_client,
        make_verifier=make_verifier,
        score_leads=score_leads,
        suggest_outreach=suggest_outreach,
        place_postcodes=_place_postcodes,
        make_fetcher=Fetcher,
        crawl_site=crawl_site,
        check_mx=has_mx,
        crawl_delay=CRAWL_DELAY,
    )
    return run_local(search, home or prospektor_home(), on_status, on_event, parts)
