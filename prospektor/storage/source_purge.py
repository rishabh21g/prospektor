"""Remove everything an org holds from one customer-key source.

A value is the source's when its row says so: `source`, or `via_source` for what exists only
because of it. A lead goes when no record of another source is left to describe it. One
transaction, one org: every statement names it.
"""

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

_TAGGED = "(source = :source OR via_source = :source)"

_COUNT = text(f"""
SELECT (SELECT count(*) FROM lead_contacts WHERE org_id = :org_id AND {_TAGGED}) AS tagged_values,
       (SELECT count(*) FROM (
            SELECT lead_id FROM lead_contacts WHERE org_id = :org_id AND {_TAGGED}
            UNION
            SELECT lead_id FROM lead_sources WHERE org_id = :org_id AND {_TAGGED}) touched) AS tagged_leads
""")

# A lead whose core fields are the source's, or which no other source's record describes.
_DELETE_CORE = text("DELETE FROM leads WHERE org_id = :org_id AND core_source = :source RETURNING id")
_DELETE_ORPHANS = text(f"""
DELETE FROM leads l
 USING (SELECT DISTINCT lead_id FROM lead_sources WHERE org_id = :org_id AND {_TAGGED}) t
 WHERE l.id = t.lead_id AND l.org_id = :org_id
   AND NOT EXISTS (SELECT 1 FROM lead_sources s
                    WHERE s.lead_id = l.id AND s.org_id = :org_id
                      AND s.source <> :source AND s.via_source IS DISTINCT FROM :source)
RETURNING l.id
""")

# A lead that stays, whose website only the source supplied: the site goes with its crawl status.
_CLEAR_WEBSITE = text("""
UPDATE leads l SET website = NULL, domain = NULL, crawl_status = NULL, updated_at = now()
  FROM lead_contacts c
 WHERE c.org_id = :org_id AND l.org_id = :org_id AND c.lead_id = l.id
   AND c.kind = 'website' AND c.source = :source AND c.value = l.website
""")

# The flags as they will be once the tagged rows are gone; run before those rows are deleted.
_KEPT = "NOT (c.source = :source OR coalesce(c.via_source = :source, false))"
_REFRESH_FLAGS = text(f"""
UPDATE leads l SET
    has_website = l.website IS NOT NULL,
    has_phone = EXISTS (SELECT 1 FROM lead_contacts c WHERE c.lead_id = l.id AND c.kind = 'phone' AND {_KEPT}),
    has_email = EXISTS (SELECT 1 FROM lead_contacts c WHERE c.lead_id = l.id AND c.kind = 'email' AND {_KEPT}),
    has_verified_email = EXISTS (SELECT 1 FROM lead_contacts c WHERE c.lead_id = l.id AND c.kind = 'email'
                                    AND c.verification = 'ok' AND {_KEPT}),
    updated_at = now()
  FROM (SELECT DISTINCT lead_id FROM lead_contacts WHERE org_id = :org_id AND {_TAGGED}) t
 WHERE l.id = t.lead_id AND l.org_id = :org_id
""")

_DELETE_CONTACTS = text(f"DELETE FROM lead_contacts WHERE org_id = :org_id AND {_TAGGED}")
_DELETE_SOURCES = text(f"DELETE FROM lead_sources WHERE org_id = :org_id AND {_TAGGED}")

# Pages a search has not resolved yet, with their resume tokens.
_CLEAR_PAGES = text("""
UPDATE search_tasks SET result = NULL
 WHERE org_id = :org_id AND lead_id = '' AND stage LIKE :pages AND result IS NOT NULL
""")

_RECOUNT = text("""
UPDATE searches s SET lead_count = (SELECT count(*) FROM leads l WHERE l.search_id = s.id AND l.org_id = :org_id)
 WHERE s.org_id = :org_id AND :source = ANY(s.sources) AND s.status IN ('done','partial')
""")

# Which values a file holds is not recorded, so every file that did not leave the source out goes.
_EXPIRE_EXPORTS = text("""
UPDATE exports SET status = 'expired', object_key = NULL
 WHERE org_id = :org_id AND status = 'done' AND NOT (:source = ANY(exclude_sources))
RETURNING id
""")
_FAIL_OPEN_EXPORTS = text("""
UPDATE exports SET status = 'failed', error = 'The data this file was being built from was purged.', finished_at = now()
 WHERE org_id = :org_id AND status IN ('queued','running') AND NOT (:source = ANY(exclude_sources))
RETURNING id
""")


@dataclass(frozen=True)
class Purged:
    values: int
    leads: int
    export_ids: tuple[str, ...]  # their files are deleted by the caller, after the commit


async def tagged(session: AsyncSession, org_id: str, source: str) -> tuple[int, int]:
    """(values, leads) a purge would touch now."""
    row = (await session.execute(_COUNT, {"org_id": org_id, "source": source})).one()
    return row.tagged_values, row.tagged_leads


async def purge(session: AsyncSession, org_id: str, source: str) -> Purged:
    scope = {"org_id": org_id, "source": source}
    # Counted first: a tagged value of a lead that goes whole is removed by the cascade, not by name.
    values, _ = await tagged(session, org_id, source)
    leads = len((await session.execute(_DELETE_CORE, scope)).all())
    leads += len((await session.execute(_DELETE_ORPHANS, scope)).all())
    await session.execute(_CLEAR_WEBSITE, scope)
    await session.execute(_REFRESH_FLAGS, scope)
    await session.execute(_DELETE_CONTACTS, scope)
    await session.execute(_DELETE_SOURCES, scope)
    await session.execute(_CLEAR_PAGES, {"org_id": org_id, "pages": f"discover:{source}:%"})
    await session.execute(_RECOUNT, scope)
    files = [*(await session.execute(_EXPIRE_EXPORTS, scope)).scalars(), *(await session.execute(_FAIL_OPEN_EXPORTS, scope)).scalars()]
    return Purged(values=values, leads=leads, export_ids=tuple(files))
