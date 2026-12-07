"""Local mode's ports: leads in memory, and the v1 files under $PROSPEKTOR_HOME for everything shared."""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from pathlib import Path

import duckdb

from prospektor.core.emails import clean_email, email_kind
from prospektor.core.models import BBox, Contact, IcpSignals, Lead, MailProfile, SiteResult
from prospektor.core.normalize import clean_url, domain_of, e164, unique
from prospektor.core.store import CrawlCache
from prospektor.discovery import overture
from prospektor.pipeline.events import (
    DiscoverCompleted,
    Event,
    PlanSources,
    SearchFinished,
    SearchStarted,
    StageCompleted,
    Tick,
    message,
)
from prospektor.pipeline.models import Place
from prospektor.taxonomy.tree import load
from prospektor.verify.cache import VerifyCache

# A locality seen on fewer places than this is more likely a typo than a place name.
_MIN_PLACES_PER_LOCALITY = 3


class MemoryLeads:
    """LeadStore in a dict. dicts keep insertion order, which is the position until set_order."""

    def __init__(self) -> None:
        self._leads: dict[str, dict[str, Lead]] = {}
        # (search, lead) -> customer-key source -> what its `lead_sources` row would hold.
        self.enrichments: dict[tuple[str, str], dict[str, dict]] = {}

    def _update(self, search_id: str, lead_id: str, **fields) -> None:
        leads = self._leads[search_id]
        leads[lead_id] = leads[lead_id].model_copy(update=fields)

    async def add(self, search_id: str, leads: list[Lead]) -> list[str]:
        stored = self._leads.setdefault(search_id, {})
        for lead in leads:
            stored.setdefault(lead.id, lead)
        return [lead.id for lead in leads]

    async def get(self, search_id: str, lead_id: str) -> Lead | None:
        return self._leads.get(search_id, {}).get(lead_id)

    async def list(self, search_id: str) -> list[Lead]:
        return [*self._leads.get(search_id, {}).values()]

    async def set_contacts(
        self,
        search_id: str,
        lead_id: str,
        *,
        phones: list[Contact],
        emails: list[Contact],
        crawl_status: str | None,
        site_text: str | None,
    ) -> None:
        self._update(
            search_id, lead_id, phones=phones, emails=emails, crawl_status=crawl_status, site_text=site_text
        )

    async def set_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        answers = {
            email.value: {"mx": email.mx, "verification": email.verification, "verified_by": email.verified_by}
            for email in emails
        }
        stored = self._leads[search_id][lead_id].emails
        answered = [email.model_copy(update=answers.get(email.value, {})) for email in stored]
        self._update(search_id, lead_id, emails=answered)

    async def add_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        stored = self._leads[search_id][lead_id].emails
        known = {(email.value, email.source) for email in stored}
        new = [email for email in emails if (email.value, email.source) not in known]
        self._update(search_id, lead_id, emails=[*stored, *new])

    async def add_enrichment(
        self, search_id: str, lead_id: str, source: str, *, connection_id: str, record_id: str,
        phones: list[Contact], emails: list[Contact], attributes: dict,
    ) -> None:  # fmt: skip
        lead = self._leads[search_id][lead_id]
        self.enrichments.setdefault((search_id, lead_id), {}).setdefault(
            source, {"connection_id": connection_id, "record_id": record_id, "attributes": attributes}
        )
        known = {(contact.value, contact.source) for contact in (*lead.phones, *lead.emails)}
        fresh = [[c for c in group if (c.value, c.source) not in known] for group in (phones, emails)]
        self._update(search_id, lead_id, phones=[*lead.phones, *fresh[0]], emails=[*lead.emails, *fresh[1]])

    async def enriched_by(self, search_id: str, lead_id: str) -> set[str]:
        return set(self.enrichments.get((search_id, lead_id), {}))

    async def remove_emails(self, search_id: str, lead_id: str, values: list[str]) -> None:
        kept = [email for email in self._leads[search_id][lead_id].emails if email.value not in values]
        self._update(search_id, lead_id, emails=kept)

    async def set_mail(self, search_id: str, lead_id: str, mail: MailProfile) -> None:
        self._update(search_id, lead_id, mail=mail)

    async def set_score(
        self,
        search_id: str,
        lead_id: str,
        *,
        score: int,
        reasons: list[str] | None,
        signals: IcpSignals | None,
        model: str | None = None,
    ) -> None:
        self._update(search_id, lead_id, icp_score=score, icp_reasons=reasons, icp_signals=signals)

    async def set_opener(self, search_id: str, lead_id: str, *, angle: str | None, opener: str | None) -> None:
        self._update(search_id, lead_id, outreach_angle=angle, outreach_opener=opener)

    async def set_order(self, search_id: str, lead_ids: list[str]) -> None:
        leads = self._leads[search_id]
        self._leads[search_id] = {lead_id: leads[lead_id] for lead_id in lead_ids}


class MemoryScratch:
    def __init__(self) -> None:
        self._postcodes: dict[str, dict[str, set[str]]] = {}

    async def save_postcodes(self, search_id: str, places: dict[str, set[str]]) -> None:
        self._postcodes[search_id] = places

    async def postcodes(self, search_id: str) -> dict[str, set[str]]:
        return self._postcodes.get(search_id, {})


class FileSiteCache:
    """SiteCache over v1's crawl.sqlite, opened on first use so a search that never crawls leaves no file."""

    def __init__(self, path: Path):
        self._path = path
        self._cache: CrawlCache | None = None

    def _open(self) -> CrawlCache:
        self._cache = self._cache or CrawlCache(self._path)
        return self._cache

    async def get(self, url: str, *, need_text: bool = False, retry_blocked: bool = False) -> SiteResult | None:
        return self._open().get(url, need_text=need_text, retry_blocked=retry_blocked)

    async def put(self, result: SiteResult, *, browser: bool = False) -> None:
        self._open().put(result, browser=browser)

    def close(self) -> None:
        if self._cache:
            self._cache.close()


class FileVerificationCache:
    """VerificationCache over v1's verify.sqlite, opened on first use."""

    def __init__(self, path: Path):
        self._path = path
        self._cache: VerifyCache | None = None

    def _open(self) -> VerifyCache:
        self._cache = self._cache or VerifyCache(self._path)
        return self._cache

    async def get(self, email: str) -> str | None:
        return self._open().get(email)

    async def put(self, email: str, provider: str, status: str) -> None:
        self._open().put(email, provider, status)

    def close(self) -> None:
        if self._cache:
            self._cache.close()


class FileGeocodeCache:
    """GeocodeCache over v1's geocode.json, in the format `discovery.geocode.geocode` writes."""

    def __init__(self, home: Path):
        self._home = home
        self._file = home / "geocode.json"

    def _read(self) -> dict:
        return json.loads(self._file.read_text()) if self._file.exists() else {}

    async def get(self, key: str) -> Place | None:
        place = self._read().get(key)
        return Place.model_validate(place) if place else None

    async def put(self, key: str, place: Place) -> None:
        cache = self._read() | {key: place.model_dump()}
        self._home.mkdir(parents=True, exist_ok=True)
        # Written beside the file and renamed over it: other searches never read half a file.
        partial = self._file.with_name(f"{self._file.name}.{secrets.token_hex(4)}.partial")
        try:
            partial.write_text(json.dumps(cache, indent=2))
            partial.replace(self._file)
        finally:
            partial.unlink(missing_ok=True)


def _release_date(release: str) -> str:
    """Overture releases are named by date, e.g. 2026-09-23.1."""
    return release.partition(".")[0]


def place_postcodes(places: Path) -> dict[str, set[str]]:
    """Every locality name in the region (all categories), squashed to a-z0-9, with its postcodes."""
    rows = duckdb.execute(
        """
        SELECT regexp_replace(lower(locality), '[^a-z0-9]', '', 'g') AS place, list(DISTINCT postcode)
        FROM read_parquet(?) WHERE locality IS NOT NULL GROUP BY place HAVING count(*) >= ?
        """,
        [str(places), _MIN_PLACES_PER_LOCALITY],
    ).fetchall()
    return {place: {postcode for postcode in postcodes if postcode} for place, postcodes in rows if place}


def to_lead(row: dict, release: str) -> Lead:
    fetched = _release_date(release)
    websites = [clean_url(url) for url in row["websites"] or []]
    # Prefer a site on the business's own domain over a social or directory page.
    website = next((url for url in websites if domain_of(url)), None) or next(iter(websites), None)
    return Lead(
        id=row["id"],
        name=row["name"].strip(),
        category=row["category"] or row["basic_category"],
        address=row["address"],
        locality=row["locality"],
        postcode=row["postcode"],
        region=row["region"],
        country=row["country"],
        lat=round(row["lat"], 6),
        lng=round(row["lng"], 6),
        website=website,
        domain=domain_of(website),
        phones=[Contact(value=p, fetched=fetched) for p in unique(e164(phone, row["country"]) for phone in row["phones"] or [])],
        emails=[
            Contact(value=e, kind=email_kind(e), fetched=fetched)
            for e in unique(clean_email(email) for email in row["emails"] or [])
        ],
        socials=unique(row["socials"] or []),
        confidence=row["confidence"],
    )


class OvertureExtract:
    """Places from v1's per-region Overture extract under $PROSPEKTOR_HOME/overture."""

    source = "overture"

    def __init__(self, home: Path, place_postcodes: Callable[[Path], dict[str, set[str]]] = place_postcodes):
        self._home = home
        self._place_postcodes = place_postcodes

    def release(self) -> str:
        return overture.current_release(self._home)

    def is_local(self, bbox: BBox, release: str) -> bool:
        return overture.region_cache_path(bbox, self._home, release).exists()

    def _extract(self, bbox: BBox, release: str) -> Path:
        return overture.fetch_region(bbox, self._home, release)

    def vocabulary(self, bbox: BBox, release: str) -> set[str]:
        return overture.category_vocabulary(self._extract(bbox, release))

    def candidates(self, bbox: BBox, release: str, categories: list[str], min_confidence: float) -> list[Lead]:
        # Expanded as the lake expands them, so a place known only by its basic category is in its parents too.
        wanted = sorted({*load().expand(categories), *categories})
        rows = overture.query_places(self._extract(bbox, release), wanted, min_confidence)
        return [to_lead(row, release) for row in rows]

    def place_postcodes(self, bbox: BBox, release: str) -> dict[str, set[str]]:
        return self._place_postcodes(self._extract(bbox, release))


def said_in_v1(event: Event) -> bool:
    """Whether v1 printed a line for this. The rest stay off the terminal so its output is unchanged."""
    if isinstance(event, (SearchStarted, PlanSources, DiscoverCompleted, SearchFinished, Tick)):
        return False
    return not isinstance(event, StageCompleted) or event.stage == "verify"


class StatusEvents:
    """Events to the caller: every event to on_event, and v1's status lines to on_status."""

    def __init__(self, on_status: Callable[[str], None], on_event: Callable[[Event], None] | None = None):
        self._on_status = on_status
        self._on_event = on_event

    async def emit(self, search_id: str, event: Event) -> None:
        if self._on_event:
            self._on_event(event)
        if said_in_v1(event):
            for line in message(event).splitlines():
                self._on_status(line)
