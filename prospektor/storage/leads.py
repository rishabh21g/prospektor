"""LeadStore on `leads`, `lead_contacts` and `lead_sources`.

Ids: `add` takes candidates under their source record id and stores each under its deterministic
`lead_` id, which it returns. Every other call, and every `Lead` read back, uses the `lead_` id:
it is the `lead_id` of the lead's `search_tasks` rows.

Two writers of one lead (a repeated merge beside an enrich) do not undo each other:
- every contact write first locks the lead's row, so they run one after the other;
- merge (`set_contacts`) owns which phone and email rows exist and where they came from, and
  carries over the MX and verification answers already stored for an address it keeps;
- enrich (`set_emails`) owns those answers and neither adds nor removes an address; what its finder
  returned is appended (`add_emails`) under the finder's own source, which a later merge keeps.
"""

# `list` is also a method below, and the annotations after it must not resolve to it.
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Row, func, literal, null, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.models import Contact, IcpSignals, Lead, MailProfile, SourceRecord
from prospektor.db import models
from prospektor.pipeline.chain import PATTERN_GUESS
from prospektor.sources.spec import ORG_SCOPED_SOURCES
from prospektor.storage.caches import FINDERS, SITE_CRAWL, url_key
from prospektor.storage.lane import Lane
from prospektor.taxonomy.tree import load as load_taxonomy

LEADS = models.Lead.__table__
CONTACTS = models.LeadContact.__table__
SOURCES = models.LeadSource.__table__
SEARCHES = models.Search.__table__
SITES = models.SiteCache.__table__

CUSTOMER_SOURCES = ORG_SCOPED_SOURCES
CRAWLED = "crawl"  # Contact.source for a value read off the site; stored as `site_crawl`
ENRICHED = "enrich:domain"  # `lead_sources.match_rule` of a record a customer-key provider returned for the lead's domain
_ROWS_PER_STATEMENT = 1000
_SAME_NAMED = (
    "name", "category", "address", "locality", "postcode", "region", "country", "lat", "lng", "website",
    "domain", "confidence", "crawl_status", "icp_score", "outreach_angle", "outreach_opener",
)  # fmt: skip

_LOCK_LEAD = text(
    "SELECT 1 FROM leads WHERE id = :lead_id AND search_id = :search_id AND org_id = :org_id FOR UPDATE"
)
_REFRESH_FLAGS = text("""
UPDATE leads l SET
    has_website = l.website IS NOT NULL,
    has_phone = c.phone, has_email = c.email, has_verified_email = c.verified, updated_at = now()
FROM (SELECT coalesce(bool_or(kind = 'phone'), false) AS phone,
             coalesce(bool_or(kind = 'email'), false) AS email,
             coalesce(bool_or(kind = 'email' AND verification = 'ok'), false) AS verified
      FROM lead_contacts WHERE lead_id = :lead_id) c
WHERE l.id = :lead_id
""")
_ANSWER = text("""
UPDATE lead_contacts SET
    mx = CAST(:mx AS boolean), verification = CAST(:verification AS text),
    verified_at = CASE WHEN CAST(:verification AS text) IS NULL THEN NULL
                       WHEN verification IS DISTINCT FROM CAST(:verification AS text) THEN now()
                       ELSE verified_at END,
    verified_by = CASE WHEN CAST(:verification AS text) IS NULL THEN NULL
                       ELSE COALESCE(CAST(:verified_by AS text), verified_by) END
WHERE lead_id = :lead_id AND kind = 'email' AND value = :value
""")
# The customer-key source that alone supplied the lead's website: what was crawled from that site
# exists only because of it, and is purged with it.
_SITE_SUPPLIER = text("""
SELECT c.source FROM lead_contacts c JOIN leads l ON l.id = c.lead_id
 WHERE c.lead_id = :lead_id AND c.org_id = :org_id AND l.org_id = :org_id
   AND c.kind = 'website' AND c.value = l.website AND c.key_scope = 'customer'
 ORDER BY c.source LIMIT 1
""")
_REORDER = text("""
UPDATE leads SET position = o.position - 1, updated_at = now()
FROM unnest(CAST(:lead_ids AS text[])) WITH ORDINALITY AS o(id, position)
WHERE leads.id = o.id COLLATE "C" AND leads.search_id = :search_id AND leads.org_id = :org_id
  AND leads.id >= :low AND leads.id < :high
""")


def category_path(category: str | None) -> list[str]:
    """The lead's category and every broader one, so a filter on a parent finds it."""
    taxonomy = load_taxonomy()
    if category in taxonomy:
        return taxonomy.path(category)
    return [category] if category else []


def key_scope(source: str) -> str:
    return "customer" if source in CUSTOMER_SOURCES else "platform"


def _stored_source(contact: Contact) -> str:
    return SITE_CRAWL if contact.source == CRAWLED else contact.source


def _method(source: str) -> str | None:
    """How a value was obtained, beside its source. A crawled value's method is the extractor's, not kept here."""
    if source in FINDERS:
        return "finder"
    return {SITE_CRAWL: None, PATTERN_GUESS: "guess"}.get(source, "dataset")


def _when(fetched: str | None, default: datetime) -> datetime:
    """A contact's ISO date as a time. One with no date gets the search's, and reads back with it."""
    return datetime.fromisoformat(fetched).replace(tzinfo=UTC) if fetched else default


def _chunks(rows: list[dict]) -> Iterator[list[dict]]:
    for start in range(0, len(rows), _ROWS_PER_STATEMENT):
        yield rows[start : start + _ROWS_PER_STATEMENT]


def _contact(row: Row) -> Contact:
    return Contact(
        value=row.value,
        source=CRAWLED if row.source == SITE_CRAWL else row.source,
        page=row.page_url,
        confirmed=row.confirmed_on_site,
        kind=row.email_kind,
        mx=row.mx,
        verification=row.verification,
        verified_by=row.verified_by,
        fetched=row.fetched_at.astimezone(UTC).date().isoformat(),
    )


def mail_of(attributes: dict[str, Any] | None) -> MailProfile | None:
    stored = (attributes or {}).get("mail")
    return MailProfile.model_validate(stored) if stored else None


def _lead(row: Row, contacts: Iterable[Row], site_text: str | None) -> Lead:
    by_kind: dict[str, list[Row]] = {"phone": [], "email": [], "social": [], "website": []}
    for contact in contacts:
        by_kind[contact.kind].append(contact)
    return Lead(
        **{name: getattr(row, name) for name in _SAME_NAMED},
        id=row.id,
        source=row.core_source,
        phones=[_contact(contact) for contact in by_kind["phone"]],
        emails=[_contact(contact) for contact in by_kind["email"]],
        socials=[contact.value for contact in by_kind["social"]],
        icp_reasons=row.icp_reasons,
        icp_signals=IcpSignals.model_validate(row.icp_signals) if row.icp_signals else None,
        mail=mail_of(row.attributes),
        site_text=site_text,
    )


class MissingConnection(LookupError):
    """A customer-key value was handed over without the connection whose key fetched it: a bug in the caller."""


class PgLeads:
    """releases is the plan's pinned release per source, recorded on the rows `add` writes.

    connections names, per customer-key source, the org's connection whose key fetched its values:
    such a value is never stored without it.
    """

    def __init__(
        self,
        db: AsyncSession | Lane,
        org_id: str | None = None,
        releases: dict[str, str] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        connections: dict[str, str] | None = None,
    ):
        self._db = Lane.of(db, org_id)
        if self._db.org_id is None:
            raise ValueError("Leads are tenant rows: an org id is required.")
        self._org_id = self._db.org_id
        self._releases = releases or {}
        self._connections = connections or {}
        self._now = now
        self._created: dict[str, datetime] = {}

    async def _created_at(self, search_id: str) -> datetime:
        if search_id not in self._created:
            found = await self._db.execute(
                select(SEARCHES.c.created_at).where(SEARCHES.c.id == search_id, SEARCHES.c.org_id == self._org_id)
            )
            created_at = found.scalar_one_or_none()
            if created_at is None:
                raise LookupError(f"No search {search_id} in this org.")
            self._created[search_id] = created_at
        return self._created[search_id]

    async def _id_range(self, search_id: str) -> tuple[str, str]:
        """Every lead id of the search, as a range: it prunes the query to one partition."""
        low = ids.time_prefix("lead", await self._created_at(search_id))
        return low, low + "~"

    async def lead_id(self, search_id: str, source: str, source_record_id: str) -> str:
        """The `lead_` id a candidate has, or would have, in this search."""
        return ids.lead_id(search_id, ids.place_key(source, source_record_id), await self._created_at(search_id))

    def _tag(self, source: str, held: dict[str, str] | None = None) -> dict:
        """`key_scope`, and for a customer-key source the connection the value came through."""
        scope = key_scope(source)
        if scope == "platform":
            return {"key_scope": scope, "connection_id": None}
        connection_id = (held or {}).get(source) or self._connections.get(source)
        if not connection_id:
            raise MissingConnection(f"A value from {source} has no connection to be stored under.")
        return {"key_scope": scope, "connection_id": connection_id}

    def _contact_row(
        self,
        kind: str,
        rank: int,
        contact: Contact,
        owner: dict,
        default_when: datetime,
        *,
        held: dict[str, str] | None = None,
        site_via: str | None = None,
    ) -> dict:
        source = _stored_source(contact)
        return owner | self._tag(source, held) | {
            "kind": kind,
            "value": contact.value,
            "source": source,
            "via_source": site_via if source == SITE_CRAWL else None,
            "page_url": contact.page,
            "method": _method(source),
            "fetched_at": _when(contact.fetched, default_when),
            "source_release": self._releases.get(source),
            "confirmed_on_site": contact.confirmed,
            "rank": rank,
            "email_kind": contact.kind if kind == "email" else None,
            "mx": contact.mx,
            "verification": contact.verification,
            "verified_at": self._now() if contact.verification else None,
            "verified_by": contact.verified_by,
        }

    def _rows(
        self, lead: Lead, position: int, search_id: str, created_at: datetime
    ) -> tuple[dict, list[dict], list[dict]]:
        key = ids.place_key(lead.source, lead.id)
        owner = {"org_id": self._org_id, "search_id": search_id}
        child = owner | {"lead_id": ids.lead_id(search_id, key, created_at)}
        listed = [Contact(value=value, source=lead.source) for value in lead.socials]
        website = [Contact(value=lead.website, source=lead.website_source or lead.source)] if lead.website else []
        groups = (("website", website), ("social", listed), ("phone", lead.phones), ("email", lead.emails))
        lead_row = owner | {
            **lead.model_dump(include=set(_SAME_NAMED)),
            "id": child["lead_id"],
            "place_key": key,
            "position": position,
            "category_ids": category_path(lead.category),
            "core_source": lead.source,
            "icp_reasons": lead.icp_reasons if lead.icp_reasons is not None else null(),
            "icp_signals": lead.icp_signals.model_dump(mode="json") if lead.icp_signals else null(),
            "has_website": bool(lead.website),
            "has_phone": bool(lead.phones),
            "has_email": bool(lead.emails),
            "has_verified_email": any(email.verification == "ok" for email in lead.emails),
        }
        contacts = [
            self._contact_row(kind, rank, contact, child, created_at)
            for kind, group in groups
            for rank, contact in enumerate(group)
        ]
        # A lead that entity resolution did not build (a plain extract) is its own single record.
        records = lead.records or [SourceRecord(source=lead.source, record_id=lead.id)]
        sources = [
            child | self._tag(record.source) | {
                "source": record.source,
                "source_record_id": record.record_id,
                "source_release": record.release or self._releases.get(record.source),
                "fetched_at": created_at,
                "via_source": record.via_source,
                "match_rule": record.match_rule,
                "match_score": record.match_score,
            }
            for record in records
        ]  # fmt: skip
        return lead_row, contacts, sources

    async def _insert(self, table: Any, rows: list[dict], returning: Any = None) -> set[str]:
        """Multi-row inserts that skip what is already there; the ids actually inserted, when asked for."""
        inserted: set[str] = set()
        statement = insert(table).on_conflict_do_nothing()
        for chunk in _chunks(rows):
            if returning is None:
                await self._db.execute(statement, chunk)
            else:
                inserted.update((await self._db.execute(statement.returning(returning), chunk)).scalars())
        return inserted

    async def add(self, search_id: str, leads: list[Lead]) -> list[str]:
        """Two resolves of one search at once: the second waits on the first's rows, then inserts nothing.

        Contacts and sources are written only for the leads this call inserted, so a lead already
        stored keeps what later stages did to it.
        """
        created_at = await self._created_at(search_id)
        rows = [self._rows(lead, position, search_id, created_at) for position, lead in enumerate(leads)]
        new = await self._insert(LEADS, [lead_row for lead_row, _, _ in rows], returning=LEADS.c.id)
        await self._insert(CONTACTS, [c for lead_row, contacts, _ in rows if lead_row["id"] in new for c in contacts])
        await self._insert(SOURCES, [s for lead_row, _, sources in rows if lead_row["id"] in new for s in sources])
        return [lead_row["id"] for lead_row, _, _ in rows]

    async def _site_texts(self, rows: list[Row]) -> dict[str, str | None]:
        """The text excerpt is not copied to the lead: it is read from `site_cache`."""
        keys = {url_key(row.website) for row in rows if row.website and row.crawl_status == "ok"}
        if not keys:
            return {}
        found = await self._db.execute(select(SITES.c.url_key, SITES.c.text).where(SITES.c.url_key.in_(keys)))
        return {row.url_key: row.text for row in found}

    @staticmethod
    def _text_of(row: Row, texts: dict[str, str | None]) -> str | None:
        return texts.get(url_key(row.website)) if row.website and row.crawl_status == "ok" else None

    async def get(self, search_id: str, lead_id: str) -> Lead | None:
        found = await self._db.execute(
            select(LEADS).where(LEADS.c.id == lead_id, LEADS.c.search_id == search_id, LEADS.c.org_id == self._org_id)
        )
        row = found.one_or_none()
        if row is None:
            return None
        contacts = await self._db.execute(
            select(CONTACTS).where(CONTACTS.c.lead_id == lead_id).order_by(CONTACTS.c.kind, CONTACTS.c.rank)
        )
        return _lead(row, contacts, self._text_of(row, await self._site_texts([row])))

    async def list(self, search_id: str) -> list[Lead]:
        low, high = await self._id_range(search_id)
        found = await self._db.execute(
            select(LEADS)
            .where(LEADS.c.search_id == search_id, LEADS.c.org_id == self._org_id, LEADS.c.id >= low, LEADS.c.id < high)
            .order_by(LEADS.c.position.nulls_last(), LEADS.c.id)
        )
        rows = found.all()
        contacts: dict[str, list[Row]] = {row.id: [] for row in rows}
        for contact in await self._db.execute(
            select(CONTACTS)
            .where(CONTACTS.c.search_id == search_id, CONTACTS.c.lead_id >= low, CONTACTS.c.lead_id < high)
            .order_by(CONTACTS.c.lead_id, CONTACTS.c.kind, CONTACTS.c.rank)
        ):
            contacts.setdefault(contact.lead_id, []).append(contact)
        texts = await self._site_texts(rows)
        return [_lead(row, contacts[row.id], self._text_of(row, texts)) for row in rows]

    async def _lock(self, search_id: str, lead_id: str) -> bool:
        """The lead's row lock, held to the end of the caller's transaction. False when there is no such lead."""
        owner = {"lead_id": lead_id, "search_id": search_id, "org_id": self._org_id}
        return (await self._db.execute(_LOCK_LEAD, owner)).first() is not None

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
        """Replaces the lead's phone and email rows. site_text is not stored; it stays in `site_cache`."""
        if not await self._lock(search_id, lead_id):
            return
        answered = await self._db.execute(
            select(CONTACTS.c.value, CONTACTS.c.mx, CONTACTS.c.verification, CONTACTS.c.verified_at, CONTACTS.c.verified_by)
            .where(CONTACTS.c.lead_id == lead_id, CONTACTS.c.kind == "email")
        )  # fmt: skip
        known = {row.value: row for row in answered}
        # A customer-key value that is written back keeps the connection it was stored under.
        tagged = await self._db.execute(
            select(CONTACTS.c.source, CONTACTS.c.connection_id)
            .where(CONTACTS.c.lead_id == lead_id, CONTACTS.c.connection_id.is_not(None))
        )  # fmt: skip
        held = {row.source: row.connection_id for row in tagged}
        supplier = await self._db.execute(_SITE_SUPPLIER, {"lead_id": lead_id, "org_id": self._org_id})
        tags = {"held": held, "site_via": supplier.scalar_one_or_none()}
        await self._db.execute(
            CONTACTS.delete().where(CONTACTS.c.lead_id == lead_id, CONTACTS.c.kind.in_(("phone", "email")))
        )
        owner = {"org_id": self._org_id, "search_id": search_id, "lead_id": lead_id}
        default_when = await self._created_at(search_id)
        rows = [self._contact_row("phone", rank, phone, owner, default_when, **tags) for rank, phone in enumerate(phones)]
        for rank, email in enumerate(emails):
            row = self._contact_row("email", rank, email, owner, default_when, **tags)
            rows.append(_keep_answer(row, known.get(email.value)))
        await self._insert(CONTACTS, rows)
        await self._db.execute(LEADS.update().where(LEADS.c.id == lead_id).values(crawl_status=crawl_status))
        await self._db.execute(_REFRESH_FLAGS, {"lead_id": lead_id})

    async def set_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        if not emails or not await self._lock(search_id, lead_id):
            return
        answers = [
            {
                "lead_id": lead_id, "value": email.value, "mx": email.mx, "verification": email.verification,
                "verified_by": email.verified_by,
            }
            for email in emails
        ]
        await self._db.execute(_ANSWER, answers)
        await self._db.execute(_REFRESH_FLAGS, {"lead_id": lead_id})

    async def add_emails(self, search_id: str, lead_id: str, emails: list[Contact]) -> None:
        if not emails or not await self._lock(search_id, lead_id):
            return
        last = await self._db.execute(
            select(func.coalesce(func.max(CONTACTS.c.rank), -1))
            .where(CONTACTS.c.lead_id == lead_id, CONTACTS.c.org_id == self._org_id, CONTACTS.c.kind == "email")
        )  # fmt: skip
        first = last.scalar_one() + 1
        owner = {"org_id": self._org_id, "search_id": search_id, "lead_id": lead_id}
        default_when = await self._created_at(search_id)
        rows = [
            self._contact_row("email", first + rank, email, owner, default_when) for rank, email in enumerate(emails)
        ]
        await self._insert(CONTACTS, rows)
        await self._db.execute(_REFRESH_FLAGS, {"lead_id": lead_id})

    async def add_enrichment(
        self,
        search_id: str,
        lead_id: str,
        source: str,
        *,
        connection_id: str,
        record_id: str,
        phones: list[Contact],
        emails: list[Contact],
        attributes: dict[str, Any],
    ) -> None:
        """One `lead_sources` row for the provider's record, and its values after the lead's own.

        Every row carries the connection, so `key_scope` is `customer` and a purge of the source finds
        them all. The lead keeps its own source rows, so that purge leaves it whole.
        """
        if key_scope(source) != "customer":
            raise ValueError(f"{source} is not a customer-key source.")
        if not await self._lock(search_id, lead_id):
            return
        owner = {"org_id": self._org_id, "search_id": search_id, "lead_id": lead_id}
        held = {source: connection_id}
        record = owner | self._tag(source, held) | {
            "source": source, "source_record_id": record_id, "source_release": None, "fetched_at": self._now(),
            "via_source": None, "match_rule": ENRICHED, "match_score": None, "attributes": attributes,
        }  # fmt: skip
        await self._insert(SOURCES, [record])
        last = await self._db.execute(
            select(CONTACTS.c.kind, func.max(CONTACTS.c.rank))
            .where(CONTACTS.c.lead_id == lead_id, CONTACTS.c.org_id == self._org_id)
            .group_by(CONTACTS.c.kind)
        )  # fmt: skip
        first = {row[0]: row[1] + 1 for row in last}
        default_when = await self._created_at(search_id)
        rows = [
            self._contact_row(kind, first.get(kind, 0) + rank, contact, owner, default_when, held=held)
            | {"method": "enrichment"}
            for kind, group in (("phone", phones), ("email", emails))
            for rank, contact in enumerate(group)
        ]
        await self._insert(CONTACTS, rows)
        await self._db.execute(_REFRESH_FLAGS, {"lead_id": lead_id})

    async def enriched_by(self, search_id: str, lead_id: str) -> set[str]:
        found = await self._db.execute(
            select(SOURCES.c.source).where(
                SOURCES.c.lead_id == lead_id, SOURCES.c.org_id == self._org_id, SOURCES.c.search_id == search_id,
                SOURCES.c.key_scope == "customer", SOURCES.c.match_rule == ENRICHED,
            )  # fmt: skip
        )
        return set(found.scalars())

    async def remove_emails(self, search_id: str, lead_id: str, values: list[str]) -> None:
        if not values or not await self._lock(search_id, lead_id):
            return
        await self._db.execute(
            CONTACTS.delete().where(
                CONTACTS.c.lead_id == lead_id, CONTACTS.c.kind == "email", CONTACTS.c.value.in_(values)
            )
        )
        await self._db.execute(_REFRESH_FLAGS, {"lead_id": lead_id})

    async def _update(self, search_id: str, lead_id: str, **values: Any) -> None:
        await self._db.execute(
            LEADS.update()
            .where(LEADS.c.id == lead_id, LEADS.c.search_id == search_id, LEADS.c.org_id == self._org_id)
            .values(updated_at=self._now(), **values)
        )

    async def set_mail(self, search_id: str, lead_id: str, mail: MailProfile) -> None:
        """Kept under `attributes.mail`: merged in, so other attributes stay as they are."""
        merged = LEADS.c.attributes.op("||")(literal({"mail": mail.model_dump(mode="json")}, JSONB))
        await self._update(search_id, lead_id, attributes=merged)

    async def set_website(
        self, search_id: str, lead_id: str, *, website: str, domain: str | None, source: str, method: str, confidence: float
    ) -> bool:
        """Fills an empty website only, so a source's own value is never replaced and a repeat changes
        nothing. The match is kept under `attributes.website_match`."""
        if not await self._lock(search_id, lead_id):
            return False
        now = self._now()
        fetched = now.astimezone(UTC).date().isoformat()
        match = {"source": source, "method": method, "confidence": confidence, "fetched": fetched}
        filled = await self._db.execute(
            LEADS.update()
            .where(
                LEADS.c.id == lead_id, LEADS.c.search_id == search_id, LEADS.c.org_id == self._org_id,
                LEADS.c.website.is_(None),
            )
            .values(
                website=website, domain=domain, has_website=True, updated_at=now,
                attributes=LEADS.c.attributes.op("||")(literal({"website_match": match}, JSONB)),
            )
            .returning(LEADS.c.id)
        )  # fmt: skip
        if filled.first() is None:
            return False
        owner = {"org_id": self._org_id, "search_id": search_id, "lead_id": lead_id}
        found = Contact(value=website, source=source, fetched=fetched)
        await self._insert(CONTACTS, [self._contact_row("website", 0, found, owner, now) | {"method": method}])
        return True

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
        await self._update(
            search_id,
            lead_id,
            ai_model=model,
            icp_score=score,
            icp_reasons=reasons if reasons is not None else null(),
            icp_signals=signals.model_dump(mode="json") if signals else null(),
        )

    async def set_opener(self, search_id: str, lead_id: str, *, angle: str | None, opener: str | None) -> None:
        await self._update(search_id, lead_id, outreach_angle=angle, outreach_opener=opener)

    async def set_order(self, search_id: str, lead_ids: list[str]) -> None:
        low, high = await self._id_range(search_id)
        owner = {"search_id": search_id, "org_id": self._org_id, "low": low, "high": high}
        await self._db.execute(_REORDER, owner | {"lead_ids": lead_ids})


def _keep_answer(row: dict, known: Row | None) -> dict:
    """An answer enrich already stored for this address survives the merge that rewrites its row."""
    if known is None:
        return row
    mx = row["mx"] if row["mx"] is not None else known.mx
    verification = row["verification"] or known.verification
    if verification != known.verification:
        return row | {"mx": mx, "verification": verification}
    return row | {"mx": mx, "verification": verification, "verified_at": known.verified_at, "verified_by": known.verified_by}
