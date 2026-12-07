"""Foursquare OS Places.

Not yet confirmed against the live data: it is behind an account (the Places Portal, or the gated Hugging Face dataset),
so this is built to the documented schema and layout and has only ever read fixture files.
"""

import os
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
import httpx

from prospektor.core.files import claim_partial, clear_dead_partials, release_partial
from prospektor.core.models import BBox
from prospektor.sources.base import Country, Dropped, ExtractStats, Release, Scope, standard_reasons
from prospektor.sources.bulk import normalise
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.record import Address, PlaceRecord
from prospektor.sources.spec import Capability, CredentialSpec, Licence, Provides, SourceSpec
from prospektor.taxonomy.mapping import load_mapping

TOKEN_ENV = "PROSPEKTOR_FOURSQUARE_OS_TOKEN"
# The dataset's file listing answers without an account; the files themselves do not.
RELEASES_URL = "https://huggingface.co/api/datasets/foursquare/fsq-os-places/tree/main/release"
LOCATION = "hf://datasets/foursquare/fsq-os-places/release/dt={release}/places/parquet/*.parquet"
# The copy streams a filter over about 100 remote files; it runs in a service limited to 1024M.
MEMORY_LIMIT = "384MB"

SPEC = SourceSpec(
    name="foursquare_os",
    kind="bulk",
    capabilities=frozenset({Capability.DISCOVER}),
    provides=frozenset(
        {Provides.PHONE, Provides.WEBSITE, Provides.EMAIL, Provides.SOCIALS, Provides.COORDINATES, Provides.CLOSURE}
    ),
    credential=CredentialSpec(scope="platform", env_var=TOKEN_ENV),
    licence=Licence(
        name="Apache-2.0",
        url="https://fsq-os-places-us-east-1.s3.amazonaws.com/NOTICE.txt",
        attribution="© 2025 Foursquare Labs, Inc. All rights reserved. Foursquare OS Places, licensed under Apache-2.0.",
    ),
    data_scope="shared",
    default_enabled=True,
    verified=False,
)

_COLUMNS = (
    "fsq_place_id, name, latitude, longitude, address, locality, region, postcode, country, "
    "date_refreshed, date_closed, tel, website, email, facebook_id, instagram, twitter, "
    "fsq_category_ids, fsq_category_labels, unresolved_flags"
)
_BATCH = 5_000
_SOCIAL = {
    "facebook_id": "https://www.facebook.com/{}",
    "instagram": "https://www.instagram.com/{}",
    "twitter": "https://twitter.com/{}",
}


def _fetch_listing() -> list[dict[str, Any]]:
    response = httpx.get(RELEASES_URL, timeout=10)
    response.raise_for_status()
    return response.json()


def _where(scope: Scope) -> str:
    if isinstance(scope, BBox):
        return (
            f"longitude BETWEEN {scope.west} AND {scope.east} AND latitude BETWEEN {scope.south} AND {scope.north}"
        )
    if not scope.code.isalpha():
        raise ValueError(f"unexpected country: {scope.code!r}")
    return f"country = '{scope.code}'"


class FoursquareOsConnector:
    spec = SPEC

    def __init__(
        self,
        location: str = LOCATION,
        fetch_listing: Callable[[], list[dict[str, Any]]] = _fetch_listing,
        token: Callable[[], str | None] = lambda: os.environ.get(TOKEN_ENV),
    ):
        self._location = location
        self._fetch_listing = fetch_listing
        self._token = token

    def list_releases(self) -> list[Release]:
        """Release folders are named `dt=YYYY-MM-DD`; the date is the release id."""
        try:
            names = [entry["path"].rpartition("dt=")[2] for entry in self._fetch_listing() if "dt=" in entry["path"]]
            days = sorted({date.fromisoformat(name) for name in names}, reverse=True)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as error:
            raise SourceError(f"the Foursquare OS release listing could not be read: {type(error).__name__}") from error
        return [
            Release(id=day.isoformat(), published_on=day, location=self._location.format(release=day.isoformat()))
            for day in days
        ]

    def _download(self, release: Release, scope: Scope, work_dir: Path) -> Path:
        key = scope.code if isinstance(scope, Country) else f"{scope.west:.3f}_{scope.south:.3f}"
        raw = work_dir / f"foursquare_os-{release.id}-{key}.parquet"
        if raw.exists():
            return raw
        remote = "://" in release.location
        token = self._token() if remote else None
        if remote and not token:
            # Never another product's key: an org's Foursquare API credential is under different terms.
            raise SourceRejected(f"foursquare_os needs {TOKEN_ENV}")
        work_dir.mkdir(parents=True, exist_ok=True)
        clear_dead_partials(work_dir, f"{raw.name}.")
        partial, alive = claim_partial(raw)
        con = duckdb.connect(config={"memory_limit": MEMORY_LIMIT, "threads": 2, "preserve_insertion_order": False})
        try:
            if remote:
                con.execute("INSTALL httpfs; LOAD httpfs;")
                con.execute("CREATE SECRET fsq (TYPE huggingface, TOKEN ?)", [token])
            con.execute(
                f"""
                COPY (SELECT {_COLUMNS} FROM read_parquet('{release.location}') WHERE {_where(scope)})
                TO '{partial}' (FORMAT parquet)
                """
            )
        except duckdb.Error as error:
            partial.unlink(missing_ok=True)
            # The message may quote the request; only its class is passed on.
            if isinstance(error, duckdb.HTTPException) and "40" in str(error):
                raise SourceRejected("foursquare_os: the token was refused") from None
            raise SourceError(
                f"foursquare_os {release.id}: {type(error).__name__}", retry=not isinstance(error, duckdb.BinderException)
            ) from None
        finally:
            con.close()
            release_partial(alive)
        partial.replace(raw)
        return raw

    def records(self, release: Release, scope: Scope, work_dir: Path, dropped: Dropped) -> Iterator[PlaceRecord]:
        raw = self._download(release, scope, work_dir)
        con = duckdb.connect()
        try:
            cursor = con.execute("SELECT * FROM read_parquet(?)", [str(raw)])
            names = [column[0] for column in cursor.description]
            while rows := cursor.fetchmany(_BATCH):
                for row in rows:
                    record = self.normalise(dict(zip(names, row)), release.id, dropped)
                    if record is not None:
                        yield record
        finally:
            con.close()

    def normalise(self, row: dict[str, Any], release: str, dropped: Dropped | None = None) -> PlaceRecord | None:
        dropped = dropped if dropped is not None else Dropped()
        name = (row["name"] or "").strip()
        country = (row["country"] or "").upper()
        if not name:
            dropped.no_name += 1
            return None
        if len(country) != 2:
            dropped.no_country += 1
            return None
        fetched = date.fromisoformat(release)
        closed_on = normalise.parse_date(row["date_closed"]) if row["date_closed"] else None
        flags = row.get("unresolved_flags") or []
        located = row["latitude"] is not None and row["longitude"] is not None
        labels = normalise.unique(row["fsq_category_labels"] or [])
        socials = [url.format(row[column]) for column, url in _SOCIAL.items() if row.get(column)]
        if row["date_closed"]:
            status = "permanently_closed"
        else:
            # A Placemaker's unconfirmed report is a doubt, not a closure.
            status = "unknown" if "closed" in flags or "doesnt_exist" in flags else "open"
        return PlaceRecord(
            source="foursquare_os",
            source_record_id=row["fsq_place_id"],
            release=release,
            fetched_at=fetched,
            name=name,
            source_categories=labels,
            category_ids=load_mapping("foursquare_os").canonical(labels),
            address=Address(
                freeform=row["address"],
                locality=row["locality"],
                region=row["region"],
                postcode=row["postcode"],
                country=country,
            ),
            lat=round(float(row["latitude"]), 6) if located else None,
            lng=round(float(row["longitude"]), 6) if located else None,
            geo_precision="point" if located else "none",
            websites=normalise.websites([row["website"]], "foursquare_os", fetched),
            phones=normalise.phones([row["tel"]], country, "foursquare_os", fetched),
            emails=normalise.emails([row["email"]], "foursquare_os", fetched),
            socials=socials,
            operating_status=status,
            closed_on=closed_on,
            source_updated_on=normalise.parse_date(row["date_refreshed"]) if row["date_refreshed"] else None,
            data_scope="shared",
        )

    def validate(self, stats: ExtractStats, previous: ExtractStats | None) -> list[str]:
        return standard_reasons(stats, previous)
