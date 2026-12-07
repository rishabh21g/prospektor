"""Remove stored values that a suppression entry covers.

The scheduler's `suppression.purge` job runs this as `prospektor_admin`: it crosses orgs. A global
entry removes matching email rows of `lead_contacts` in every org and the shared cache rows; an
org's own entry reaches only that org's rows and no cache. Set-based and idempotent: a second run,
or two runs at once, find nothing left to remove.

Matching is `core/suppression.py`'s: an email entry is the SHA-256 of the lowercased address, a
domain entry covers the domain, its subdomains and every address at them.
"""

from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import Actor, audit

PURGED = "suppression.purged"
_LEADS_PER_STATEMENT = 5000

# With an entry id: that entry, whichever list it is on. Without: every entry of the global list.
_ENTRY = """
((CAST(:entry_id AS bigint) IS NOT NULL AND e.id = CAST(:entry_id AS bigint))
 OR (CAST(:entry_id AS bigint) IS NULL AND e.org_id IS NULL))
"""

# The host and each parent domain down to two labels, as `_parents` gives them.
_PARENTS = """
SELECT sha256(convert_to(array_to_string(d.labels[n:], '.'), 'UTF8'))
  FROM (SELECT string_to_array({host}, '.') AS labels) d,
       generate_series(1, array_length(d.labels, 1) - 1) AS n
"""

_DELETE_CONTACTS = text(f"""
WITH hit AS (
    SELECT DISTINCT c.lead_id, c.kind, c.value, c.source
      FROM lead_contacts c
     CROSS JOIN LATERAL (
            SELECT 'email' AS kind, sha256(convert_to(lower(btrim(c.value)), 'UTF8')) AS value_hash
            UNION ALL
            SELECT 'domain', parent.value_hash
              FROM ({_PARENTS.format(host="substring(lower(btrim(c.value)) from '@([^@]*)$')")}) AS parent(value_hash)
           ) candidate
      JOIN suppression_entries e ON e.kind = candidate.kind AND e.value_hash = candidate.value_hash
     WHERE c.kind = 'email'
       AND (e.org_id IS NULL OR e.org_id = c.org_id)
       AND {_ENTRY}
)
DELETE FROM lead_contacts c USING hit
 WHERE c.lead_id = hit.lead_id AND c.kind = hit.kind AND c.value = hit.value AND c.source = hit.source
RETURNING c.org_id, c.lead_id
""")

# Of the lead flags, only the two an email row can change.
_REFRESH_FLAGS = text("""
UPDATE leads l
   SET has_email = c.email, has_verified_email = c.verified, updated_at = now()
  FROM (SELECT g.lead_id,
               coalesce(bool_or(lc.kind = 'email'), false) AS email,
               coalesce(bool_or(lc.kind = 'email' AND lc.verification = 'ok'), false) AS verified
          FROM unnest(CAST(:lead_ids AS text[])) AS g(lead_id)
          LEFT JOIN lead_contacts lc ON lc.lead_id = g.lead_id COLLATE "C"
         GROUP BY g.lead_id) c
 WHERE l.id = c.lead_id COLLATE "C"
""")

# The caches are shared by every org, so only the global list may empty them.
_DELETE_VERIFICATIONS = text(f"""
DELETE FROM verification_cache v USING suppression_entries e
 WHERE e.org_id IS NULL AND e.kind = 'email' AND v.email_hash = e.value_hash AND {_ENTRY}
""")
_DELETE_SITES = text(f"""
DELETE FROM site_cache s USING suppression_entries e
 WHERE e.org_id IS NULL AND e.kind = 'domain' AND {_ENTRY}
   AND e.value_hash IN ({_PARENTS.format(host="lower(s.domain)")})
""")


@dataclass(frozen=True)
class Purged:
    """Contact rows removed per org, and the shared cache rows dropped."""

    contacts: dict[str, int] = field(default_factory=dict)
    leads: int = 0
    verifications: int = 0
    sites: int = 0


async def purge(session: AsyncSession, entry_id: int | None = None) -> Purged:
    """Remove what `entry_id` covers, or with no id what any global entry covers.

    In the caller's transaction. Each org that held a value gets one `audit_log` row with the count,
    never the value.
    """
    scope = {"entry_id": entry_id}
    removed = (await session.execute(_DELETE_CONTACTS, scope)).all()
    contacts: dict[str, int] = {}
    for row in removed:
        contacts[row.org_id] = contacts.get(row.org_id, 0) + 1
    lead_ids = sorted({row.lead_id for row in removed})
    for start in range(0, len(lead_ids), _LEADS_PER_STATEMENT):
        await session.execute(_REFRESH_FLAGS, {"lead_ids": lead_ids[start : start + _LEADS_PER_STATEMENT]})
    verifications = (await session.execute(_DELETE_VERIFICATIONS, scope)).rowcount
    sites = (await session.execute(_DELETE_SITES, scope)).rowcount
    for org_id, count in sorted(contacts.items()):
        target = str(entry_id) if entry_id is not None else None
        actor = Actor(actor_type="system", org_id=org_id)
        await audit(session, actor, PURGED, target_type="suppression_entry", target_id=target, meta={"contacts": count})
    return Purged(contacts=contacts, leads=len(lead_ids), verifications=verifications, sites=sites)
