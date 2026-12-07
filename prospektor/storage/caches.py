"""The shared caches on Postgres: `site_cache`, `verification_cache`, `email_finder_cache`, `geocode_cache`.

No org: they hold only what a public website published or a platform key returned. Each write is
one upsert in which the newer observation wins, so two writers of one key cannot leave the older one.
"""

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import Row, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.models import BBox, Found, SiteResult
from prospektor.core.normalize import clean_url, domain_of
from prospektor.db import models
from prospektor.pipeline.events import VERIFIERS
from prospektor.pipeline.models import Place
from prospektor.pipeline.ports import Finds
from prospektor.storage.lane import Lane

SITES = models.SiteCache.__table__
VERIFICATIONS = models.VerificationCache.__table__
GEOCODES = models.GeocodeCache.__table__
FINDS = models.EmailFinderCache.__table__

SITE_CRAWL = "site_crawl"
GEOCODER = "nominatim"
FINDER = "icypeas"
# The platform-key finders whose results the shared cache may hold: the `provider` CHECK of
# `email_finder_cache` (migration 0015). A finder whose answers name people is never cached.
FINDERS = frozenset({FINDER, "hunter", "anymailfinder"})
# `VERIFIERS` (pipeline.events) are the verifiers whose answers the shared cache may hold: the
# `provider` CHECK of `verification_cache` (migration 0015).
# The shape version 1 of the extractor writes: contacts and a text excerpt. LocalBusiness and registry
# extraction would be version 2; raising the minimum then makes these rows stale.
EXTRACTOR_VERSION = 1
MIN_EXTRACTOR_VERSION = 1
# Errors have no row: the crawl stage does not cache them.
SITE_TTL = {"ok": timedelta(days=30), "robots": timedelta(days=7), "blocked": timedelta(days=7)}
VERIFICATION_TTL = timedelta(days=30)
GEOCODE_TTL = timedelta(days=180)
FINDER_TTL = timedelta(days=30)  # an estimate
CACHED_VERIFICATIONS = frozenset({"ok", "catch_all", "invalid", "disposable"})
_DEFAULT_PORTS = {"http": 80, "https": 443}

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def url_key(url: str) -> str:
    """Scheme and host lowercased, default port, fragment and trailing slash removed."""
    cleaned = clean_url(url) or ""
    try:
        parts = urlsplit(cleaned)
        port = parts.port
    except ValueError:
        return cleaned
    host = (parts.hostname or "").lower()
    scheme = parts.scheme.lower()
    if port and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return urlunsplit((scheme, host, parts.path.rstrip("/"), parts.query, ""))


def _site_domain(url: str, key: str) -> str:
    """The registered domain; the full host for a shared host."""
    return domain_of(url) or urlsplit(key).hostname or key


def _newest_wins(table: Any, row: dict, key: tuple[str, ...], observed: str) -> Any:
    """Upsert that keeps the stored row when it was observed after this one."""
    statement = insert(table).values(row)
    return statement.on_conflict_do_update(
        index_elements=list(key),
        set_={name: statement.excluded[name] for name in row if name not in key},
        where=table.c[observed] <= statement.excluded[observed],
    )


async def site_of_domain(session: AsyncSession, domain: str, *, since: datetime, now: datetime) -> Row | None:
    """The newest usable crawl of any page of a domain fetched since `since`: what the single-record
    lookup answers from. The row itself, for its `fetched_at` and `final_url`."""
    found = await session.execute(
        select(SITES)
        .where(SITES.c.domain == domain, SITES.c.fetched_at >= since, SITES.c.expires_at > now)
        .where(SITES.c.extractor_version >= MIN_EXTRACTOR_VERSION)
        .order_by(SITES.c.fetched_at.desc())
        .limit(1)
    )
    return found.one_or_none()


class PgSiteCache:
    """SiteCache on `site_cache`. The crawl role's only table besides its task rows (ruling 8).

    `fetched_at` is the clock at `put`, and a result read back carries that day (UTC) as `fetched`.
    """

    def __init__(self, db: AsyncSession | Lane, now: Clock = utc_now):
        self._db = Lane.of(db)
        self._now = now

    async def get(self, url: str, *, need_text: bool = False, retry_blocked: bool = False) -> SiteResult | None:
        found = await self._db.execute(
            select(SITES).where(
                SITES.c.url_key == url_key(url),
                SITES.c.expires_at > self._now(),
                SITES.c.extractor_version >= MIN_EXTRACTOR_VERSION,
            )
        )
        row = found.one_or_none()
        if row is None:
            return None
        if need_text and row.status == "ok" and row.text is None:
            return None
        # A block is only final for the tiers that met it: the browser tier gets one try at it.
        if retry_blocked and row.status == "blocked" and not row.browser_tried:
            return None
        return SiteResult(
            url=url,
            status=row.status,
            emails=[Found.model_validate(seen) for seen in row.emails],
            phones=[Found.model_validate(seen) for seen in row.phones],
            pages=row.pages,
            text=row.text,
            fetched=row.fetched_at.astimezone(UTC).date().isoformat(),
        )

    async def put(self, result: SiteResult, *, browser: bool = False) -> None:
        if result.status not in SITE_TTL:
            return
        now, key = self._now(), url_key(result.url)
        row = {
            "url_key": key,
            "domain": _site_domain(result.url, key),
            "source": SITE_CRAWL,
            "status": result.status,
            "browser_tried": browser,
            "pages": result.pages,
            "emails": [seen.model_dump(mode="json") for seen in result.emails],
            "phones": [seen.model_dump(mode="json") for seen in result.phones],
            "text": result.text,
            "extractor_version": EXTRACTOR_VERSION,
            "fetched_at": now,
            "expires_at": now + SITE_TTL[result.status],
        }
        await self._db.execute(_newest_wins(SITES, row, ("url_key",), "fetched_at"))


def email_hash(email: str) -> bytes:
    """The table must not become a list of addresses, so the key is a hash."""
    return hashlib.sha256(email.strip().lower().encode()).digest()


class PgVerificationCache:
    def __init__(self, db: AsyncSession | Lane, now: Clock = utc_now):
        self._db = Lane.of(db)
        self._now = now

    async def get(self, email: str) -> str | None:
        found = await self._db.execute(
            select(VERIFICATIONS.c.status).where(
                VERIFICATIONS.c.email_hash == email_hash(email), VERIFICATIONS.c.expires_at > self._now()
            )
        )
        return found.scalar_one_or_none()

    async def put(self, email: str, provider: str, status: str) -> None:
        """Raises ValueError for what a shared cache may not hold."""
        if provider not in VERIFIERS:
            raise ValueError(f"The shared verification cache takes platform verifiers' answers only, not {provider!r}.")
        if status not in CACHED_VERIFICATIONS:
            raise ValueError(f"A {status!r} answer is not cached.")
        now = self._now()
        row = {
            "email_hash": email_hash(email),
            "provider": provider,
            "status": status,
            "checked_at": now,
            "expires_at": now + VERIFICATION_TTL,
        }
        await self._db.execute(_newest_wins(VERIFICATIONS, row, ("email_hash",), "checked_at"))


class PgFinderCache:
    """`email_finder_cache`: what a platform-key finder knows for a domain, an empty answer included."""

    def __init__(self, db: AsyncSession | Lane, now: Clock = utc_now):
        self._db = Lane.of(db)
        self._now = now

    async def get(self, domain: str, provider: str) -> Finds | None:
        found = await self._db.execute(
            select(FINDS.c.emails, FINDS.c.checked_at).where(
                FINDS.c.domain == domain, FINDS.c.provider == provider, FINDS.c.expires_at > self._now()
            )
        )
        row = found.one_or_none()
        if row is None:
            return None
        return Finds(emails=list(row.emails), checked=row.checked_at.astimezone(UTC).date())

    async def put(self, domain: str, provider: str, finds: Finds) -> None:
        """Raises ValueError for what a shared cache may not hold."""
        if provider not in FINDERS:
            raise ValueError(f"The shared finder cache takes platform-key finders only, not {provider!r}.")
        now = self._now()
        row = {
            "domain": domain,
            "provider": provider,
            "found": bool(finds.emails),
            "emails": finds.emails,
            "checked_at": now,
            "expires_at": now + FINDER_TTL,
        }
        await self._db.execute(_newest_wins(FINDS, row, ("domain", "provider"), "checked_at"))


class PgGeocodeCache:
    """Found places only. A cached miss reads as None, so the stage asks the geocoder again."""

    def __init__(self, db: AsyncSession | Lane, now: Clock = utc_now):
        self._db = Lane.of(db)
        self._now = now

    async def get(self, key: str) -> Place | None:
        found = await self._db.execute(
            select(GEOCODES).where(
                GEOCODES.c.query_key == key, GEOCODES.c.found, GEOCODES.c.expires_at > self._now()
            )
        )
        row = found.one_or_none()
        if row is None:
            return None
        bbox = BBox(west=row.bbox_west, south=row.bbox_south, east=row.bbox_east, north=row.bbox_north)
        return Place(name=row.name, lat=row.lat, lng=row.lng, bbox=bbox)

    async def put(self, key: str, place: Place) -> None:
        now = self._now()
        row = {
            "query_key": key,
            "provider": GEOCODER,
            "found": True,
            "name": place.name,
            "lat": place.lat,
            "lng": place.lng,
            "bbox_west": place.bbox.west,
            "bbox_south": place.bbox.south,
            "bbox_east": place.bbox.east,
            "bbox_north": place.bbox.north,
            "raw": place.model_dump(mode="json"),
            "fetched_at": now,
            "expires_at": now + GEOCODE_TTL,
        }
        await self._db.execute(_newest_wins(GEOCODES, row, ("query_key",), "fetched_at"))
