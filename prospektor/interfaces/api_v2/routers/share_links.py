"""Share links: a member makes a secret address; whoever holds it reads a reduced page."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import audit
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2 import shared_results
from prospektor.interfaces.api_v2.deps import AuditActor, DbSession, Org, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.schemas.share_links import (
    SharedRead,
    SharedResults,
    ShareLink,
    ShareLinkCreate,
    ShareLinkCreated,
    ShareLinkList,
    ShareTarget,
)
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import lists, search_reads
from prospektor.storage import share_links as store
from prospektor.storage.share_links import Target

router = APIRouter(tags=["share-links"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]

SHARE_PATH = "/s"
_SEARCH_READY = ("done", "partial")
_TITLE_CHARS = 120
_NO_STORE = "no-store"


def share_url(origin: str, token: str) -> str:
    return f"{origin}{SHARE_PATH}/{token}"


def _shape(row: Row) -> ShareLink:
    target = store.target_of(row)
    return ShareLink(
        id=row.id,
        target=ShareTarget(kind=target.kind, id=target.id),
        title=row.title,
        created_by=row.created_by_user_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


async def _target(session: AsyncSession, org_id: str, body: ShareLinkCreate) -> tuple[Target, str]:
    """The search or list the body names, and the title a link to it gets when none is sent."""
    if body.search_id is not None:
        search = await search_reads.get(session, org_id, body.search_id)
        if search is None:
            raise not_found()
        if search.status not in _SEARCH_READY:
            raise ApiError(
                409, "search_not_ready", "This search has no finished results to share.", details={"status": search.status}
            )
        return Target("search", search.id), f"{search.category_query} in {search.region_name or search.region_query}"
    found = await lists.get(session, org_id, body.list_id or "")
    if found is None:
        raise not_found()
    return Target("list", found.id), found.name


@router.post(
    "/share-links",
    status_code=201,
    responses=error_responses(
        "403 email_not_verified", "404 not_found", "409 search_not_ready", "422 validation_failed"
    ),
)
async def create_share_link(
    body: ShareLinkCreate,
    response: Response,
    session: DbSession,
    org: Org,
    principal: Writer,
    actor: AuditActor,
    settings: Settings,
) -> ShareLinkCreated:
    """The address is in this answer and nowhere afterwards: only the hash of its secret is stored."""
    if settings.email_verification_required and principal.kind == "user":
        if not await search_reads.email_verified(session, principal.actor_id):
            raise ApiError(403, "email_not_verified", "Verify your email address before sharing.")
    target, default_title = await _target(session, org.org_id, body)
    try:
        row, token = await store.create(
            session,
            org.org_id,
            target=target,
            title=body.title or default_title[:_TITLE_CHARS],
            days=body.expires_in_days,
            user_id=principal.user_id,
        )
    except store.TooManyLinks:
        raise validation_failed(
            {"search_id" if target.kind == "search" else "list_id": f"at most {store.MAX_LIVE} live share links"},
            f"This organisation already has {store.MAX_LIVE} live share links. Revoke one first.",
        ) from None
    await audit(
        session,
        actor,
        "share_link.created",
        target_type="share_link",
        target_id=row.id,
        meta={"kind": target.kind, "of": target.id, "days": body.expires_in_days},
    )
    response.headers["Cache-Control"] = _NO_STORE
    return ShareLinkCreated(**_shape(row).model_dump(), url=share_url(settings.origin, token))


@router.get("/share-links")
async def list_share_links(
    session: DbSession, org: Org, principal: Reader, search_id: str | None = None, list_id: str | None = None
) -> ShareLinkList:
    """The links that still open, newest first. A link's address is not among what is kept."""
    rows = await store.live(session, org.org_id, search_id=search_id, list_id=list_id)
    return ShareLinkList(data=[_shape(row) for row in rows])


@router.delete("/share-links/{link_id}", status_code=204, responses=error_responses("404 not_found"))
async def revoke_share_link(link_id: str, session: DbSession, org: Org, principal: Writer, actor: AuditActor) -> Response:
    """For good: the address stops opening at once. Any member may revoke any of the org's links."""
    row = await store.revoke(session, org.org_id, link_id)
    if row is None:
        raise not_found()
    target = store.target_of(row)
    await audit(
        session,
        actor,
        "share_link.revoked",
        target_type="share_link",
        target_id=row.id,
        meta={"kind": target.kind, "of": target.id},
    )
    return Response(status_code=204)


@router.post("/public/share-links/read", responses=error_responses("404 not_found"))
@route_policy(rate_class="share")
async def read_shared(body: SharedRead, response: Response, session: DbSession, settings: Settings) -> SharedResults:
    """No credential but the token, and one answer for every token that opens nothing."""
    link = await store.by_token(session, body.token)
    if link is None:
        raise not_found()
    results = await shared_results.page(session, settings.secret_bytes, link, cursor=body.cursor, limit=body.limit)
    if results is None:
        raise not_found()
    response.headers["Cache-Control"] = _NO_STORE
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return results
