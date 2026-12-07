"""Suppression: the org's own list, and the public removal request that feeds the global one."""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from python_multipart.multipart import MultipartParseError, MultipartParser, parse_options_header
from sqlalchemy import Row

from prospektor.core.audit import audit
from prospektor.core.emails import email_domain
from prospektor.core.principal import Principal
from prospektor.core.suppression import normalise
from prospektor.core.suppression_file import MAX_ROWS, NotText, TooManyRows, ValueFile
from prospektor.interfaces.api_v2.deps import AuditActor, DbSession, Org, get_settings, require_role, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.pagination import (
    Page,
    PageParams,
    binding_of,
    counted_page_params,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
)
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.schemas.suppression import (
    Accepted,
    Added,
    AddEntries,
    Checked,
    CheckResult,
    CheckValues,
    Imported,
    Invalid,
    InvalidLine,
    Kind,
    Origin,
    RemovalConfirm,
    RemovalRequest,
    SuppressionEntry,
)
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import suppression_store as store
from prospektor.tasks import Message

logger = logging.getLogger(__name__)
router = APIRouter(tags=["suppression"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Admin = Annotated[Principal, Depends(require_role("admin"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]

_REASON_BYTES = 2000
_PURGE_QUEUE, _PURGE_TASK, _PURGE_JOB = "scheduled", "scheduled.job", "suppression.purge"


class PurgeJob(Message):
    """`scheduled.job` with `{job, args}`, the scheduler's own message shape."""

    org_id: str = ""
    job: str = _PURGE_JOB
    args: dict[str, Any]


def _shape(row: Row) -> SuppressionEntry:
    origin, _, provider = row.source.partition(":")
    return SuppressionEntry(
        id=row.id,
        kind=row.kind,
        value_hash=row.value_hash.hex(),
        reason=row.reason,
        origin=origin,
        provider=provider or None,
        source_ref=row.source_ref,
        created_by=row.created_by_user_id,
        created_at=row.created_at,
    )


def _hash_of(value: str | None) -> bytes | None:
    if value is None:
        return None
    try:
        return store.parse(value)[1]
    except ValueError as error:
        raise validation_failed({"value": str(error)}) from None


@router.get("/suppression")
async def list_entries(
    session: DbSession,
    org: Org,
    principal: Reader,
    settings: Settings,
    paging: Annotated[PageParams, Depends(counted_page_params)],
    kind: Kind | None = None,
    origin: Origin | None = None,
    value: Annotated[str | None, Query(max_length=400)] = None,
) -> Page[SuppressionEntry]:
    """The org's entries, newest first. Only hashes are stored: `value` finds an entry, it is never returned."""
    hashed = _hash_of(value)
    binding = binding_of(kind=kind, origin=origin, value_hash=hashed.hex() if hashed else None)
    before_id = None
    if paging.cursor is not None:
        position = decode_cursor(settings.secret_bytes, paging.cursor, binding)
        if not isinstance(position.get("id"), int):
            raise invalid_cursor()
        before_id = position["id"]
    rows = await store.list_entries(
        session, org.org_id, kind=kind, origin=origin, hashed=hashed, before_id=before_id, limit=paging.limit + 1
    )
    rows, more = cut(rows, paging.limit)
    total = None
    if paging.include_total:
        total = await store.count_entries(session, org.org_id, kind=kind, origin=origin, hashed=hashed)
    return Page[SuppressionEntry](
        data=[_shape(row) for row in rows],
        next_cursor=encode_cursor(settings.secret_bytes, {"id": rows[-1].id}, binding) if more else None,
        total=total,
    )


@router.post("/suppression")
@route_policy(rate_class="bulk")
async def add_entries(body: AddEntries, session: DbSession, org: Org, principal: Writer, actor: AuditActor) -> Added:
    """Adding is idempotent: a value already listed is counted in `already_present`."""
    entries: dict[tuple[str, bytes], store.NewEntry] = {}
    invalid: list[Invalid] = []
    for sent in body.entries:
        try:
            kind, hashed = store.parse(sent.value)
        except ValueError as error:
            invalid.append(Invalid(value=sent.value, error=str(error)))
            continue
        entries.setdefault((kind, hashed), store.NewEntry(kind, hashed, reason=sent.reason))
    added = await store.add_entries(session, org.org_id, entries.values(), source="manual", user_id=principal.user_id)
    if added:
        await audit(session, actor, "suppression.added", meta={"count": added})
    return Added(added=added, already_present=len(body.entries) - len(invalid) - added, invalid=invalid)


@router.delete("/suppression/{entry_id}", status_code=204, responses=error_responses("404 not_found"))
async def delete_entry(entry_id: int, session: DbSession, org: Org, principal: Admin, actor: AuditActor) -> Response:
    """Admins only, so that an opt-out is not undone casually. A global entry is not the org's to remove."""
    if not await store.delete_entry(session, org.org_id, entry_id):
        raise not_found()
    await audit(session, actor, "suppression.removed", target_type="suppression_entry", target_id=str(entry_id))
    return Response(status_code=204)


async def _uploaded(request: Request) -> tuple[ValueFile | None, str | None]:
    """Read `file` and `reason` from the multipart body as it arrives. Nothing is written to disk."""
    content_type, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        raise ApiError(400, "bad_request", "Send the file as multipart/form-data.")
    values = ValueFile()
    seen: dict[str, Any] = {"field": b"", "header": b"", "name": None, "file": False}
    reason = bytearray()

    def header_field(data: bytes, start: int, end: int) -> None:
        seen["field"] += data[start:end]

    def header_value(data: bytes, start: int, end: int) -> None:
        seen["header"] += data[start:end]

    def header_end() -> None:
        if seen["field"].lower() == b"content-disposition":
            _, disposition = parse_options_header(seen["header"])
            seen["name"] = disposition.get(b"name", b"").decode("utf-8", "replace")
        seen["field"], seen["header"] = b"", b""

    def part_data(data: bytes, start: int, end: int) -> None:
        if seen["name"] == "file":
            seen["file"] = True
            values.feed(data[start:end])
        elif seen["name"] == "reason" and len(reason) < _REASON_BYTES:
            reason.extend(data[start:end])

    def part_end() -> None:
        if seen["name"] == "file":
            values.close()
        seen["name"] = None

    parser = MultipartParser(
        boundary,
        {
            "on_header_field": header_field,
            "on_header_value": header_value,
            "on_header_end": header_end,
            "on_part_data": part_data,
            "on_part_end": part_end,
        },
    )
    async for chunk in request.stream():
        parser.write(chunk)
    parser.finalize()
    text = reason.decode("utf-8", "replace").strip()[:500] or None
    return (values if seen["file"] else None), text


@router.post(
    "/suppression/import",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {"file": {"type": "string", "format": "binary"}, "reason": {"type": "string"}},
                    }
                }
            },
        }
    },
    responses=error_responses("413 payload_too_large"),
)
@route_policy(rate_class="bulk", upload=True)
async def import_entries(
    request: Request, session: DbSession, org: Org, principal: Admin, actor: AuditActor
) -> Imported:
    """A text or CSV file: one value per line, or a column named `email` or `domain`."""
    try:
        values, reason = await _uploaded(request)
    except TooManyRows:
        raise ApiError(
            413, "payload_too_large", f"The file has more than {MAX_ROWS} rows.", details={"max_rows": MAX_ROWS}
        ) from None
    except NotText:
        raise validation_failed({"file": "must be UTF-8 text"}) from None
    except MultipartParseError:
        raise ApiError(400, "bad_request", "The multipart body is not valid.") from None
    if values is None:
        raise validation_failed({"file": "is required"})
    entries = [store.NewEntry(kind, hashed, reason=reason) for kind, hashed in values.entries]
    added = await store.add_entries(session, org.org_id, entries, source="import", user_id=principal.user_id)
    await audit(
        session, actor, "suppression.imported", meta={"added": added, "rows": values.rows, "invalid": values.invalid_count}
    )
    return Imported(
        added=added,
        already_present=len(entries) - added,
        invalid_count=values.invalid_count,
        invalid_sample=[InvalidLine(line=bad.line, value=bad.value, error=bad.error) for bad in values.invalid_sample],
    )


@router.post("/suppression/check")
@route_policy(rate_class="bulk")
async def check_values(body: CheckValues, session: DbSession, org: Org, principal: Reader) -> Checked:
    """Whether each value is blocked for this org, by its own list or the global one."""
    results = await store.check_values(session, org.org_id, body.values)
    return Checked(
        results=[CheckResult(value=r.value, kind=r.kind, blocked=r.blocked, by=r.by) for r in results]  # type: ignore[arg-type]
    )


def _proof(kind: str, normalised: str, contact_email: str) -> str | None:
    """What the contact address could prove: the address itself, or one at the domain."""
    contact = contact_email.strip().lower()
    if kind == "email":
        return "address" if contact == normalised else None
    host = email_domain(contact)
    return "domain" if host == normalised or host.endswith("." + normalised) else None


@router.post("/public/removal-requests", status_code=202)
@route_policy(rate_class="public")
async def request_removal(body: RemovalRequest, session: DbSession, actor: AuditActor, settings: Settings) -> Accepted:
    """Always the same answer. Nothing is suppressed until control of the value is shown."""
    try:
        kind, normalised = normalise(body.value)
        contact_kind, _ = normalise(body.contact_email)
    except ValueError:
        return Accepted()
    if contact_kind != "email":
        return Accepted()
    hashed = store.value_hash(normalised)
    token_id, token = await store.open_removal_request(session, kind, hashed, body.contact_email, datetime.now(UTC))
    proof = _proof(kind, normalised, body.contact_email)
    # Hashes and ids only: what an operator needs to approve the request by hand.
    await audit(
        session,
        actor,
        "removal_request.received",
        target_type="auth_token",
        target_id=token_id,
        meta={"kind": kind, "value_hash": hashed.hex(), "proof": proof or "none", "has_note": bool(body.note)},
    )
    if settings.email_mode == "log" and proof:
        logger.info("removal request %s: confirm with token %s", token_id, token)
    return Accepted()


@router.post("/public/removal-requests/confirm", status_code=204, responses=error_responses("422 invalid_token"))
@route_policy(rate_class="public")
async def confirm_removal(
    body: RemovalConfirm, session: DbSession, actor: AuditActor, send: SendAfterCommit
) -> Response:
    """The value joins the global list through `add_global_suppression`, the only way this role can write one."""
    confirmed = await store.confirm_removal(session, body.token, datetime.now(UTC))
    if confirmed is None:
        raise ApiError(422, "invalid_token", "This link is not valid, has expired or was already used.")
    token_id, entry_id = confirmed
    await audit(
        session,
        actor,
        "removal_request.confirmed",
        target_type="suppression_entry",
        target_id=str(entry_id),
        meta={"request": token_id},
    )
    send(_PURGE_QUEUE, _PURGE_TASK, PurgeJob(args={"entry_id": entry_id}))
    return Response(status_code=204)
