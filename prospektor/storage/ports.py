"""Assemble the stages' `Ports` over one task's session.

One session, one task: an `AsyncSession` is never shared between tasks, so each task builds its
own `Ports`. The ports write and never commit; the handler commits them with its task row.
"""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.models import MailProfile
from prospektor.pipeline.ports import AiSteps, Places, Ports, Scratch, SuppressionList
from prospektor.pipeline.verification import EmailChecker
from prospektor.storage.caches import PgGeocodeCache, PgSiteCache, PgVerificationCache
from prospektor.storage.events import PgEvents, ProgressGate, Publish, always
from prospektor.storage.lane import Lane
from prospektor.storage.leads import PgLeads
from prospektor.storage.suppression import load_suppression
from prospektor.verify.provider import Verifier


async def build_ports(
    session: AsyncSession,
    org_id: str,
    *,
    places: Places,
    scratch: Scratch,
    check_mx: Callable[[str], Awaitable[bool | None]],
    mail_profile: Callable[[str], Awaitable[MailProfile | None]] | None = None,
    suppression: SuppressionList | None = None,
    releases: dict[str, str] | None = None,
    connections: dict[str, str] | None = None,
    publish: Publish | None = None,
    allow_progress: ProgressGate = always,
    verifier: Verifier | None = None,
    ai: AiSteps | None = None,
) -> Ports:
    """suppression is loaded here when not given. releases is the plan's, once there is one.
    connections is, per customer-key source of the search, the connection its values are stored under.
    verifier turns verification on, with its answers cached in `verification_cache`."""
    lane = Lane(session, org_id)
    return Ports(
        leads=PgLeads(lane, releases=releases, connections=connections),
        sites=PgSiteCache(lane),
        geocodes=PgGeocodeCache(lane),
        places=places,
        suppression=await load_suppression(session, org_id) if suppression is None else suppression,
        scratch=scratch,
        events=PgEvents(lane, publish=publish, allow_progress=allow_progress),
        check_mx=check_mx,
        mail_profile=mail_profile,
        emails=EmailChecker(verifier, PgVerificationCache(lane)) if verifier else None,
        ai=ai,
    )
