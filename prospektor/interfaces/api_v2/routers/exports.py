"""Exports: the row is written here, the file by `export.build` on `worker-enrich`."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import export_file
from prospektor.core.audit import audit
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import AuditActor, DbSession, Org, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.pagination import (
    Page,
    PageParams,
    binding_of,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.schemas.exports import Export, ExportActor, ExportCreate
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import exports as store
from prospektor.storage import lists
from prospektor.storage.lead_selection import Selection
from prospektor.storage.objects import (
    LinkExpired,
    LinkRefused,
    LinkSigner,
    LocalObjectStore,
    ObjectStore,
    ObjectStoreSettings,
    export_prefix,
)
from prospektor.tasks import ExportMessage

router = APIRouter(tags=["exports"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]

BUILD_QUEUE, BUILD_TASK = "sync", "export.build"
_SEARCH_READY = ("done", "partial")
_CONTENT_TYPES = {"csv": "text/csv; charset=utf-8", "jsonl": "application/x-ndjson"}


def object_store(request: Request) -> ObjectStore:
    """The API's store signs links. Tests put their own on `app.state.object_store`."""
    state = request.app.state
    if getattr(state, "object_store", None) is None:
        settings: ApiSettings = state.resources.settings
        state.object_store = LocalObjectStore(ObjectStoreSettings().object_store_dir, LinkSigner(settings.secret_bytes))
    return state.object_store


Objects = Annotated[ObjectStore, Depends(object_store)]


def _shape(row: Row) -> Export:
    return Export(
        id=row.id,
        status=row.status,
        format=row.format,
        selection=row.selection,
        columns=row.columns,
        row_count=row.row_count,
        size_bytes=row.size_bytes,
        created_by=ExportActor(type=row.actor_type, id=row.actor_id),
        created_at=row.created_at,
        finished_at=row.finished_at,
        expires_at=row.expires_at,
        error=row.error,
    )


def _filename(row: Row) -> str:
    return f"prospektor-{row.id}.{row.format}"


def _attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"', "X-Content-Type-Options": "nosniff"}


async def check_selection(session: AsyncSession, org_id: str, selection: Selection) -> None:
    """A search or list the org does not have is `404`; a search still running is `409`."""
    if selection.search_id is not None:
        status = await store.search_status(session, org_id, selection.search_id)
        if status is None:
            raise not_found()
        if status not in _SEARCH_READY:
            raise ApiError(
                409, "search_not_ready", "This search has no finished results to export.", details={"status": status}
            )
    if selection.list_id is not None and await lists.get(session, org_id, selection.list_id) is None:
        raise not_found()


@router.post(
    "/exports",
    status_code=202,
    responses=error_responses("403 email_not_verified", "404 not_found", "409 search_not_ready"),
)
@route_policy(rate_class="export", idempotent=True)
async def create_export(
    body: ExportCreate,
    response: Response,
    session: DbSession,
    org: Org,
    principal: Writer,
    actor: AuditActor,
    settings: Settings,
    send: SendAfterCommit,
) -> Export:
    """Accepted at once; the file is built by a worker. Poll `GET /exports/{id}` until `done`."""
    if body.columns is not None:
        if body.format != "csv":
            raise validation_failed({"columns": "applies to the csv format only"})
        if unknown := export_file.unknown_columns(body.columns):
            raise validation_failed({"columns": f"unknown: {', '.join(unknown)}"})
    if settings.email_verification_required and principal.kind == "user":
        if not await store.email_verified(session, principal.actor_id):
            raise ApiError(403, "email_not_verified", "Verify your email address before exporting.")
    await check_selection(session, org.org_id, body.selection)
    row = await store.create(
        session,
        org.org_id,
        selection=body.selection,
        file_format=body.format,
        columns=body.columns,
        exclude_sources=body.exclude_sources,
        actor_type=org.actor_type,
        actor_id=org.actor_id,
    )
    await audit(
        session,
        actor,
        "export.created",
        target_type="export",
        target_id=row.id,
        meta={"format": body.format, "selection": sorted(row.selection), "excluded_sources": len(body.exclude_sources)},
    )
    send(BUILD_QUEUE, BUILD_TASK, ExportMessage(org_id=org.org_id, export_id=row.id))
    response.headers["Location"] = f"/api/v2/exports/{row.id}"
    return _shape(row)


@router.get("/exports")
async def list_exports(
    session: DbSession,
    org: Org,
    principal: Reader,
    settings: Settings,
    paging: Annotated[PageParams, Depends(page_params)],
    search_id: Annotated[str | None, Query(max_length=64)] = None,
    list_id: Annotated[str | None, Query(max_length=64)] = None,
) -> Page[Export]:
    """Newest first. `search_id` and `list_id` find the exports whose selection names that search or list."""
    binding = binding_of(search_id=search_id, list_id=list_id)
    before_id = None
    if paging.cursor is not None:
        before_id = decode_cursor(settings.secret_bytes, paging.cursor, binding).get("id")
        if not isinstance(before_id, str):
            raise invalid_cursor()
    rows = await store.page(
        session, org.org_id, search_id=search_id, list_id=list_id, before_id=before_id, limit=paging.limit + 1
    )
    rows, more = cut(rows, paging.limit)
    return Page[Export](
        data=[_shape(row) for row in rows],
        next_cursor=encode_cursor(settings.secret_bytes, {"id": rows[-1].id}, binding) if more else None,
    )


@router.get("/exports/{export_id}", responses=error_responses("404 not_found"))
async def get_export(export_id: str, session: DbSession, org: Org, principal: Reader) -> Export:
    row = await store.get(session, org.org_id, export_id)
    if row is None:
        raise not_found()
    return _shape(row)


@router.get(
    "/exports/{export_id}/download",
    status_code=302,
    response_class=Response,
    responses={
        302: {"description": "To a signed link valid 5 minutes"},
        200: {"description": "The file itself"},
        **error_responses("409 export_not_ready", "410 gone"),
    },
)
@route_policy(streaming=True)
async def download_export(
    export_id: str, session: DbSession, org: Org, principal: Reader, actor: AuditActor, objects: Objects
) -> Response:
    """A redirect to a signed link, or the file itself when the store has no public endpoint."""
    row = await store.get(session, org.org_id, export_id)
    if row is None:
        raise not_found()
    if row.status in store.OPEN or row.status == "failed":
        raise ApiError(409, "export_not_ready", "This export has no file.", details={"status": row.status})
    expired = row.status == "expired" or (row.expires_at is not None and row.expires_at <= datetime.now(UTC))
    if expired or row.object_key is None or not await objects.exists(row.object_key):
        raise ApiError(410, "gone", "This export's file has expired. Create the export again.")
    await audit(session, actor, "export.downloaded", target_type="export", target_id=row.id)
    link = objects.signed_url(row.object_key, filename=_filename(row))
    if link is not None:
        return RedirectResponse(link, status_code=302, headers={"Cache-Control": "no-store"})
    return StreamingResponse(
        objects.open(row.object_key), media_type=_CONTENT_TYPES[row.format], headers=_attachment(_filename(row))
    )


@router.delete("/exports/{export_id}", status_code=204, responses=error_responses("404 not_found"))
async def delete_export(export_id: str, session: DbSession, org: Org, principal: Writer, objects: Objects) -> Response:
    """The row and the file. A build still running finds its row gone and removes what it wrote."""
    row = await store.get(session, org.org_id, export_id)
    if row is None or not await store.delete(session, org.org_id, export_id):
        raise not_found()
    # By prefix, not by `object_key`: a build may have written the file without having recorded it yet.
    await objects.delete_prefix(export_prefix(org.org_id, export_id))
    return Response(status_code=204)


@router.get("/objects/{key:path}", include_in_schema=False)
@route_policy(streaming=True)
async def signed_object(key: str, expires: int, filename: str, signature: str, objects: Objects) -> Response:
    """Where the local store's signed links point: what the bucket's own endpoint does for an S3 store.

    The signature is the credential: it names one object and one expiry, so it opens nothing else.
    """
    if not isinstance(objects, LocalObjectStore):
        raise not_found()
    try:
        objects.verify(key, filename, expires, signature)
    except (LinkRefused, ValueError):
        raise ApiError(403, "forbidden", "This link is not valid.") from None
    except LinkExpired:
        raise ApiError(410, "gone", "This link has expired. Ask for the download again.") from None
    if not await objects.exists(key):
        raise not_found()
    file_format = key.rpartition(".")[2]
    media_type = _CONTENT_TYPES.get(file_format, "application/octet-stream")
    return StreamingResponse(objects.open(key), media_type=media_type, headers=_attachment(filename))

