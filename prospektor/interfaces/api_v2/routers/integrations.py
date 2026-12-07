"""Integrations: providers, connections, field mappings, pushes and their history.

A push is accepted here and done by `sync.plan` and `sync.run_batch` on `worker-enrich`
(`prospektor/integrations/push.py`). Credentials are sealed on the way in and never returned.
"""

import logging
from datetime import UTC, datetime
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import audit
from prospektor.core.crypto import KeyRing
from prospektor.core.principal import Principal
from prospektor.db.engine import org_sessions
from prospektor.integrations import connections as accounts
from prospektor.integrations import mapping, push, registry
from prospektor.integrations.oauth_state import Attempt, MemoryStateStore, RedisStateStore, StateStore
from prospektor.integrations.provider import Credentials, MappingRule, ProviderError, pasted_auth, submissions_left
from prospektor.integrations.provider import Provider as ProviderModule
from prospektor.interfaces.api_v2.deps import (
    AuditActor,
    DbSession,
    Org,
    get_resources,
    get_settings,
    require_role,
    require_scope,
)
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, unavailable, validation_failed
from prospektor.interfaces.api_v2.pagination import (
    Page,
    PageParams,
    binding_of,
    counted_page_params,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.routers import webhooks
from prospektor.interfaces.api_v2.routers.exports import check_selection
from prospektor.interfaces.api_v2.schemas import integrations as shapes
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import exports as export_store
from prospektor.storage import integrations as store
from prospektor.tasks import SyncMessage

logger = logging.getLogger(__name__)
router = APIRouter(tags=["integrations"])
router.include_router(webhooks.router)

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Admin = Annotated[Principal, Depends(require_role("admin"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]

_LABELS = {"hubspot": "HubSpot", "clay": "Clay", "webhook": "Webhook"}
_ENDED = ("succeeded", "partial", "failed", "cancelled")
# What a pasted credential of each kind is made of: the required field first.
_SECRET_FIELDS = {"api_key": ("api_key",), "webhook_url": ("webhook_url", "auth_header", "auth_token")}


def providers(request: Request) -> dict[str, ProviderModule]:
    """The providers this deployment offers. Tests put their own on `app.state.providers`."""
    state = request.app.state
    if getattr(state, "providers", None) is None:
        state.providers = registry.providers()
    return state.providers


def oauth_states(request: Request) -> StateStore:
    state = request.app.state
    if getattr(state, "oauth_states", None) is None:
        redis = get_resources(request).redis
        state.oauth_states = RedisStateStore(redis) if redis is not None else MemoryStateStore()
    return state.oauth_states


def key_ring(request: Request) -> KeyRing:
    shared = get_resources(request)
    return shared.key_ring or shared.settings.key_ring()


Providers = Annotated[dict[str, ProviderModule], Depends(providers)]
States = Annotated[StateStore, Depends(oauth_states)]
Ring = Annotated[KeyRing, Depends(key_ring)]
Shared = Annotated[Resources, Depends(get_resources)]


def _provider(offered: dict[str, ProviderModule], name: str) -> ProviderModule:
    found = offered.get(name)
    if found is None:
        raise not_found()
    return found


def _connection(row: Row) -> shapes.Connection:
    return shapes.Connection(
        id=row.id, provider=row.provider, label=row.label, auth_kind=row.auth_kind, status=row.status,
        capabilities=list(row.capabilities), external_account_id=row.external_account_id,
        external_account_name=row.external_account_name, scopes=list(row.scopes),
        credentials_hint=row.credentials_hint, settings=dict(row.settings or {}),
        last_validated_at=row.last_validated_at, last_used_at=row.last_used_at,
        last_error_code=row.last_error_code, last_error_at=row.last_error_at, created_by=row.created_by,
        created_at=row.created_at, disconnected_at=row.disconnected_at,
    )  # fmt: skip


def _run(row: Row, provider: str) -> shapes.SyncRun:
    counted = {name: getattr(row, name) for name in shapes.SyncRun.model_fields if name not in ("provider", "provider_credits")}
    return shapes.SyncRun(**counted, provider=provider, provider_credits=float(row.provider_credits))


def _mapping(row: Row) -> shapes.Mapping:
    return shapes.Mapping(**{name: getattr(row, name) for name in shapes.Mapping.model_fields})


async def _own_connection(session: AsyncSession, org_id: str, connection_id: str) -> Row:
    row = await store.get_connection(session, org_id, connection_id)
    # A row that only holds a live source's credential is reached through `/sources`.
    if row is None or "push" not in row.capabilities:
        raise not_found()
    return row


def _active(row: Row) -> Row:
    if row.status != "active":
        raise ApiError(409, "conflict", "Reconnect this connection first.", details={"status": row.status})
    return row


def _auth_kinds(provider: ProviderModule) -> list[Any]:
    """How the provider connects: its own way, then a pasted secret where it takes one as well."""
    pasted = pasted_auth(provider)
    return [provider.auth.kind] if pasted is None or pasted.kind == provider.auth.kind else [provider.auth.kind, pasted.kind]


def _acknowledgement(provider: ProviderModule) -> shapes.Acknowledgement | None:
    """The statement to accept before pasting a secret, where the provider publishes one."""
    pasted = pasted_auth(provider)
    if pasted is None or not (pasted.needs_acknowledgement and pasted.acknowledgement_version and pasted.acknowledgement_text):
        return None
    return shapes.Acknowledgement(version=pasted.acknowledgement_version, text=pasted.acknowledgement_text)


@router.get("/integrations")
async def list_integrations(principal: Reader, offered: Providers) -> shapes.Providers:
    return shapes.Providers(
        data=[
            shapes.Provider(
                name=name, label=_LABELS.get(name, name.capitalize()), auth_kinds=_auth_kinds(provider),
                capabilities=sorted(c.value for c in provider.capabilities if c.value in ("push", "enrich", "inbound")),
                secret_fields=[
                    shapes.SecretField(name=field, label=field.replace("_", " ").capitalize(), secret=field != "auth_header")
                    for field in _SECRET_FIELDS.get(getattr(pasted_auth(provider), "kind", ""), ())
                ],
                acknowledgement=_acknowledgement(provider),
            )  # fmt: skip
            for name, provider in sorted(offered.items())
        ]
    )


def _redirect_uri(settings: ApiSettings, provider: str) -> str:
    return f"{settings.origin}/api/v2/integrations/{provider}/oauth/callback"


def _back(settings: ApiSettings, provider: str, **query: str) -> RedirectResponse:
    target = f"{settings.origin}/app/integrations/{provider}/callback?{urlencode(query)}"
    return RedirectResponse(target, status_code=302, headers={"Cache-Control": "no-store"})


@router.get(
    "/integrations/{provider}/oauth/start",
    status_code=302,
    response_class=Response,
    responses={302: {"description": "To the provider's consent page"}, **error_responses("404 not_found")},
)
async def oauth_start(
    provider: str,
    session: DbSession,
    org: Org,
    principal: Admin,
    offered: Providers,
    states: States,
    settings: Settings,
    connection_id: Annotated[str | None, Query(max_length=64)] = None,
) -> Response:
    """Begin connecting, or reconnecting `connection_id`. The `state` answers one callback, from this session."""
    target = _provider(offered, provider)
    if connection_id is not None:
        await _own_connection(session, org.org_id, connection_id)
    attempt = Attempt(
        org_id=org.org_id, user_id=principal.actor_id, provider=provider, session_id=principal.session_id or "",
        reconnect_connection_id=connection_id,
    )  # fmt: skip
    state = await states.put(attempt)
    link = target.authorize_url(state, _redirect_uri(settings, provider))
    return RedirectResponse(link, status_code=302, headers={"Cache-Control": "no-store"})


async def _resume(session: AsyncSession, org_id: str, connection_id: str, send: Any) -> None:
    """A reconnect lets the runs that waited for it go on from the batch they stopped at."""
    for run in await store.paused_runs(session, org_id, connection_id):
        await store.set_run(session, org_id, run.id, only_if=("paused",), status="running", error_code=None, error_message=None)
        send(push.QUEUE, push.RUN_BATCH, SyncMessage(org_id=org_id, run_id=run.id, batch_no=run.batches_done))


@router.get(
    "/integrations/{provider}/oauth/callback",
    status_code=302,
    response_class=Response,
    responses={302: {"description": "To the dashboard"}, **error_responses("400 bad_request")},
)
async def oauth_callback(
    provider: str,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    offered: Providers,
    states: States,
    ring: Ring,
    shared: Shared,
    settings: Settings,
    send: SendAfterCommit,
    state: Annotated[str, Query(max_length=200)] = "",
    code: Annotated[str, Query(max_length=2000)] = "",
    error: Annotated[str | None, Query(max_length=200)] = None,
) -> Response:
    """Finish connecting: exchange the code, seal the tokens, seed the default mapping."""
    attempt = await states.take(state) if state else None
    # The session that began the attempt must be the one that ends it: nobody attaches their account to another's org.
    if (
        attempt is None
        or attempt.provider != provider
        or attempt.org_id != org.org_id
        or attempt.session_id != (principal.session_id or "")
    ):
        raise ApiError(400, "bad_request", "This connection attempt has expired. Start it again.")
    target = _provider(offered, provider)
    if error or not code:
        return _back(settings, provider, error=error or "cancelled")
    try:
        creds = await target.exchange_code(code, _redirect_uri(settings, provider))
        row, created = await accounts.connect(org_sessions(shared.sessions, org.org_id), ring, target, creds, user_id=attempt.user_id)
    except ProviderError as refused:
        logger.warning("oauth callback for %s refused: %s", provider, refused.code)
        return _back(settings, provider, error=refused.code)
    if attempt.reconnect_connection_id and attempt.reconnect_connection_id != row.id:
        return _back(settings, provider, error="different_account", connection_id=row.id)
    await audit(session, actor, "connection.created" if created else "connection.reconnected", target_type="connection", target_id=row.id, meta={"provider": provider})
    await _resume(session, org.org_id, row.id, send)
    return _back(settings, provider, connection_id=row.id)


@router.get("/connections")
async def list_connections(
    session: DbSession,
    org: Org,
    principal: Reader,
    offered: Providers,
    provider: Annotated[str | None, Query(max_length=40)] = None,
    status: Annotated[str | None, Query(max_length=40)] = None,
) -> shapes.Connections:
    names = [provider] if provider else sorted(offered)
    rows = await store.list_connections(session, org.org_id, names)
    kept = [row for row in rows if "push" in row.capabilities and (status is None or row.status == status)]
    return shapes.Connections(data=[_connection(row) for row in kept])


def _pasted(target: ProviderModule, secret: dict[str, str]) -> Credentials:
    """The credential a pasted secret makes for this provider. Raises a 422 naming the field."""
    fields = _SECRET_FIELDS.get(getattr(pasted_auth(target), "kind", ""))
    if fields is None:
        raise validation_failed({"secret": "this provider signs in at the provider; connect it there instead"})
    unknown = sorted(set(secret) - set(fields))
    if unknown or not secret.get(fields[0]):
        raise validation_failed({f"secret.{unknown[0] if unknown else fields[0]}": "not a field of this provider's credential" if unknown else "required"})
    return Credentials(**secret)


def _check_policy(target: ProviderModule, settings: dict[str, Any]) -> None:
    """A provider that names its contact policies takes no other: a row target has no contacts to make."""
    allowed = getattr(target, "contact_policies", None)
    policy = settings.get("contact_policy")
    if allowed is not None and policy is not None and policy not in allowed:
        raise validation_failed({"settings.contact_policy": f"this provider takes: {', '.join(allowed)}"})


async def _send_test(session: AsyncSession, org_id: str, target: ProviderModule, creds: Credentials) -> None:
    """Post the provider's test row, once the secret is known to be good and not connected already."""
    try:
        account = await target.validate(creds)
        existing = await store.live_connection_of(session, org_id, target.name, account.id)
        if existing is not None:
            raise ApiError(409, "conflict", "That account is already connected.", details={"connection_id": existing.id})
        await target.send_test(creds)  # type: ignore[attr-defined]
    except ProviderError as refused:
        raise validation_failed({"secret": refused.message[:300]}) from None


@router.post("/connections", status_code=201, responses=error_responses("422 validation_failed", "409 conflict"))
@route_policy(idempotent=True)
async def create_connection(
    body: shapes.ConnectionCreate,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    offered: Providers,
    ring: Ring,
    shared: Shared,
) -> shapes.Connection:
    """Connect with a pasted key or webhook URL. The provider checks it before anything is stored."""
    target = offered.get(body.provider)
    if target is None:
        raise validation_failed({"provider": "not a provider this deployment offers"})
    creds = _pasted(target, body.secret)
    needs_acknowledgement = getattr(pasted_auth(target), "needs_acknowledgement", False)
    if needs_acknowledgement and not body.acknowledgement_version:
        raise validation_failed({"acknowledgement_version": "this provider's terms must be acknowledged to connect"})
    published = _acknowledgement(target)
    if published is not None and body.acknowledgement_version != published.version:
        raise validation_failed({"acknowledgement_version": "this is not the current statement; read it again"})
    if body.send_test and not hasattr(target, "send_test"):
        raise validation_failed({"send_test": "this provider has no test to send"})
    settings = body.settings.model_dump(exclude_none=True) if body.settings else {}
    _check_policy(target, settings)
    acknowledged = None
    if needs_acknowledgement:
        acknowledged = {"text_version": body.acknowledgement_version, "user_id": principal.user_id, "at": datetime.now(UTC).isoformat()}
    if body.send_test:
        await _send_test(session, org.org_id, target, creds)
        # The test row is one of the posts a capped target takes.
        settings |= {store.SUBMISSIONS_USED: 1}
    try:
        row = await accounts.connect_pasted(
            org_sessions(shared.sessions, org.org_id), ring, target, creds, label=body.label,
            settings=settings, acknowledgement=acknowledged, user_id=principal.user_id,
        )  # fmt: skip
    except ProviderError as refused:
        raise validation_failed({"secret": refused.message[:300]}) from None
    except accounts.AlreadyConnected as existing:
        raise ApiError(409, "conflict", "That account is already connected.", details={"connection_id": existing.connection_id}) from None
    await audit(session, actor, "connection.created", target_type="connection", target_id=row.id, meta={"provider": target.name, "acknowledged": acknowledged is not None})
    return _connection(row)


@router.get("/connections/{connection_id}", responses=error_responses("404 not_found"))
async def get_connection(connection_id: str, session: DbSession, org: Org, principal: Reader) -> shapes.Connection:
    return _connection(await _own_connection(session, org.org_id, connection_id))


@router.patch("/connections/{connection_id}", responses=error_responses("422 validation_failed", "409 conflict"))
async def update_connection(
    connection_id: str,
    body: shapes.ConnectionUpdate,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    offered: Providers,
    ring: Ring,
    shared: Shared,
    send: SendAfterCommit,
) -> shapes.Connection:
    """A new pasted secret is checked by the provider and replaces the old one on the same row."""
    current = await _own_connection(session, org.org_id, connection_id)
    changed = body.settings.model_dump(exclude_none=True) if body.settings else None
    if changed and current.provider in offered:
        _check_policy(offered[current.provider], changed)
    if body.secret is not None:
        if current.auth_kind == "oauth2":
            raise validation_failed({"secret": "this connection signs in at the provider; reconnect it instead"})
        target = _provider(offered, current.provider)
        try:
            await accounts.replace_secret(org_sessions(shared.sessions, org.org_id), ring, target, connection_id, _pasted(target, body.secret))
        except ProviderError as refused:
            raise validation_failed({"secret": refused.message[:300]}) from None
        except accounts.DifferentAccount:
            raise validation_failed({"secret": "this opens a different account; connect it as a new connection"}) from None
        except accounts.AlreadyConnected as existing:
            raise ApiError(409, "conflict", "That account is already connected.", details={"connection_id": existing.connection_id}) from None
    row = await store.update_connection(session, org.org_id, connection_id, label=body.label, settings=changed or None)
    if row is None:
        raise not_found()
    if row.status == "active" and (body.secret is not None or changed):
        # A new secret is a reconnect, and a setting may lift what paused a run: they go on.
        await _resume(session, org.org_id, connection_id, send)
    await audit(session, actor, "connection.updated", target_type="connection", target_id=connection_id, meta={"fields": sorted(body.model_fields_set)})
    return _connection(row)


@router.delete("/connections/{connection_id}", status_code=204, responses=error_responses("404 not_found"))
async def delete_connection(
    connection_id: str,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    offered: Providers,
    ring: Ring,
    body: shapes.ConnectionDelete = shapes.ConnectionDelete(),  # noqa: B008
) -> Response:
    """Disconnect: the credential, the mapping and every vendor id go; the history stays.

    `purge_data` has nothing to remove for a push-only provider: it obtained no values.
    """
    row = await _own_connection(session, org.org_id, connection_id)
    target = offered.get(row.provider)
    if target is not None and row.credentials_enc is not None:
        try:
            await target.revoke(accounts.open_credentials(ring, row))
        except Exception:
            # The vendor's side is best effort; our copy of the credential goes either way.
            logger.warning("revoking connection %s at %s failed", connection_id, row.provider, exc_info=True)
    if not await store.disconnect(session, org.org_id, connection_id):
        raise not_found()
    await audit(session, actor, "connection.disconnected", target_type="connection", target_id=connection_id, meta={"provider": row.provider})
    return Response(status_code=204)


@router.post("/connections/{connection_id}/test")
async def test_connection(
    connection_id: str, session: DbSession, org: Org, principal: Admin, offered: Providers, ring: Ring, shared: Shared
) -> shapes.ConnectionTest:
    """The provider's cheapest authenticated call, with a token refreshed first when it is about to lapse."""
    row = await _own_connection(session, org.org_id, connection_id)
    target = _provider(offered, row.provider)
    now = datetime.now(UTC)
    try:
        _, creds = await accounts.fresh(org_sessions(shared.sessions, org.org_id), ring, target, connection_id, now)
        await target.validate(creds)
    except accounts.NotConnected:
        return shapes.ConnectionTest(ok=False, message="Reconnect this connection.", checked_at=now)
    except ProviderError as refused:
        if refused.code in ("auth_expired", "missing_scope"):
            await store.needs_reauth(session, org.org_id, connection_id, refused.code)
        return shapes.ConnectionTest(ok=False, message=refused.message[:300], checked_at=now)
    await store.touch(session, org.org_id, connection_id, validated=True)
    return shapes.ConnectionTest(ok=True, message="Connected.", checked_at=now)


@router.get("/connections/{connection_id}/fields", responses=error_responses("409 conflict"))
async def list_target_fields(
    connection_id: str,
    session: DbSession,
    org: Org,
    principal: Admin,
    offered: Providers,
    ring: Ring,
    shared: Shared,
    object_kind: Annotated[str, Query(max_length=20)],
) -> shapes.TargetFields:
    """The fields a mapping may write, read from the target now. Nothing of the answer is stored."""
    row = _active(await _own_connection(session, org.org_id, connection_id))
    target = _provider(offered, row.provider)
    if object_kind not in {spec.kind for spec in target.objects}:
        raise validation_failed({"object_kind": "not an object this provider has"})
    scoped = org_sessions(shared.sessions, org.org_id)
    try:
        fresh, creds = await accounts.fresh(scoped, ring, target, connection_id, datetime.now(UTC))
        ctx = accounts.context(target, fresh, creds)
        async with ctx.http:
            found = await target.describe_fields(ctx, object_kind)  # type: ignore[arg-type]
    except accounts.NotConnected as gone:
        raise ApiError(409, "conflict", "Reconnect this connection first.", details={"status": gone.code}) from None
    except ProviderError as refused:
        if refused.code in ("auth_expired", "missing_scope"):
            # In its own transaction: the request's is rolled back by the refusal below.
            async with scoped() as marking, marking.begin():
                await store.needs_reauth(marking, org.org_id, connection_id, refused.code)
            raise ApiError(409, "conflict", "Reconnect this connection first.", details={"status": "needs_reauth"}) from None
        raise unavailable("The provider could not be read just now. Try again shortly.") from None
    writable = [field for field in found if not field.read_only]
    return shapes.TargetFields(
        data=[
            shapes.TargetField(
                name=field.name, label=field.label, type=field.type, required=field.required, custom=field.custom,
                options=list(field.options) if field.options is not None else None,
            )  # fmt: skip
            for field in writable
        ]
    )


def _source_fields() -> list[shapes.SourceField]:
    return [shapes.SourceField(name=name, label=name.replace("_", " ").capitalize()) for name in mapping.SOURCE_FIELDS]


@router.get("/connections/{connection_id}/mappings")
async def get_mappings(connection_id: str, session: DbSession, org: Org, principal: Reader) -> shapes.MappingsWithSources:
    await _own_connection(session, org.org_id, connection_id)
    rows = await store.mapping_rows(session, org.org_id, connection_id)
    return shapes.MappingsWithSources(data=[_mapping(row) for row in rows], source_fields=_source_fields())


async def _stored_mappings(session: AsyncSession, org_id: str, connection_id: str) -> shapes.Mappings:
    return shapes.Mappings(data=[_mapping(row) for row in await store.mapping_rows(session, org_id, connection_id)])


@router.put("/connections/{connection_id}/mappings", responses=error_responses("422 validation_failed"))
async def put_mappings(
    connection_id: str, body: shapes.MappingsUpdate, session: DbSession, org: Org, principal: Admin, actor: AuditActor
) -> shapes.Mappings:
    """The whole set. The fields a target matches records on cannot be switched off."""
    await _own_connection(session, org.org_id, connection_id)
    rules = [MappingRule(**sent.model_dump(exclude={"is_default", "position"}, exclude_none=True)) for sent in body.mappings]
    try:
        mapping.check(rules)
    except mapping.InvalidMapping as refused:
        raise validation_failed({"mappings": str(refused)}) from None
    await store.replace_mappings(session, org.org_id, connection_id, rules, is_default=False)
    await audit(session, actor, "connection.mapping_changed", target_type="connection", target_id=connection_id, meta={"rules": len(rules)})
    return await _stored_mappings(session, org.org_id, connection_id)


@router.post("/connections/{connection_id}/mappings/reset")
async def reset_mappings(
    connection_id: str, session: DbSession, org: Org, principal: Admin, actor: AuditActor, offered: Providers
) -> shapes.Mappings:
    row = await _own_connection(session, org.org_id, connection_id)
    defaults = _provider(offered, row.provider).default_mapping()
    await store.replace_mappings(session, org.org_id, connection_id, defaults, is_default=True)
    await audit(session, actor, "connection.mapping_reset", target_type="connection", target_id=connection_id)
    return await _stored_mappings(session, org.org_id, connection_id)


@router.post("/connections/{connection_id}/pushes/preview", responses=error_responses("409 conflict"))
async def preview_push(
    connection_id: str,
    body: shapes.PushPreviewRequest,
    session: DbSession,
    org: Org,
    principal: Reader,
    offered: Providers,
    ring: Ring,
    shared: Shared,
    settings: Settings,
) -> shapes.PushPreview:
    """The first records as they would be sent, and what would be left out. Nothing is sent or stored."""
    row = _active(await _own_connection(session, org.org_id, connection_id))
    rules = await store.mappings(session, org.org_id, connection_id)
    runtime = push.PushRuntime(sessions=shared.sessions, ring=ring, providers=offered, public_origin=settings.origin)
    scoped = org_sessions(shared.sessions, org.org_id)
    found = await push.preview(scoped, row, _provider(offered, row.provider), rules, body.selection, limit=body.limit, runtime=runtime)
    return shapes.PushPreview(**found)


async def _check_cap(session: AsyncSession, org_id: str, row: Row, target: Any, selection: Any, limit: int | None) -> None:
    """A target that takes a capped number of records is not started on a push that cannot fit.

    Counted in leads, before suppression and what was sent already: the most the push could send as one record each."""
    left = submissions_left(target, row.settings) if target is not None else None
    if left is None:
        return
    selected = await store.count_selected(session, org_id, selection)
    requested = min(selected, limit) if limit else selected
    if requested > left:
        used = int((row.settings or {}).get(store.SUBMISSIONS_USED) or 0)
        raise ApiError(
            409, "conflict", f"This connection can take {left:,} more records and {requested:,} are selected. Send the first {left:,}, or connect a new one.",
            details={"submission_cap": used + left, "submissions_used": used, "remaining": left, "requested": requested},
        )  # fmt: skip


@router.post(
    "/connections/{connection_id}/pushes",
    status_code=202,
    responses=error_responses("403 email_not_verified", "409 conflict", "409 search_not_ready"),
)
@route_policy(rate_class="export", idempotent=True)
async def create_push(
    connection_id: str,
    body: shapes.PushCreate,
    request: Request,
    response: Response,
    session: DbSession,
    org: Org,
    principal: Writer,
    actor: AuditActor,
    settings: Settings,
    send: SendAfterCommit,
    offered: Providers,
) -> shapes.SyncRun:
    """Accepted at once; a worker sends the records. Poll `GET /sync-runs/{id}` for progress."""
    row = _active(await _own_connection(session, org.org_id, connection_id))
    options = body.options.model_dump(exclude_none=True) if body.options else {}
    target = offered.get(row.provider)
    if target is not None:
        _check_policy(target, options)
    if settings.email_verification_required and principal.kind == "user":
        if not await export_store.email_verified(session, principal.actor_id):
            raise ApiError(403, "email_not_verified", "Verify your email address before sending leads.")
    await check_selection(session, org.org_id, body.selection)
    await _check_cap(session, org.org_id, row, target, body.selection, options.get("limit"))
    rules = await store.mappings(session, org.org_id, connection_id)
    run, created = await store.create_run(
        session, org.org_id, connection_id,
        trigger="manual" if principal.kind == "user" else "api", selection=body.selection.stored(),
        options=options, mapping=rules,
        idempotency_key=request.headers.get("Idempotency-Key"), created_by=principal.user_id,
    )  # fmt: skip
    if created:
        await audit(session, actor, "push.started", target_type="sync_run", target_id=run.id, meta={"provider": row.provider, "selection": sorted(run.selection)})
        send(push.QUEUE, push.PLAN, SyncMessage(org_id=org.org_id, run_id=run.id))
    response.headers["Location"] = f"/api/v2/sync-runs/{run.id}"
    return _run(run, row.provider)


async def _provider_names(session: AsyncSession, org_id: str, rows: list[Row], offered: dict[str, Any]) -> dict[str, str]:
    known = await store.list_connections(session, org_id, sorted(offered)) if rows else []
    return {row.id: row.provider for row in known}


@router.get("/sync-runs")
async def list_sync_runs(
    session: DbSession,
    org: Org,
    principal: Reader,
    settings: Settings,
    offered: Providers,
    paging: Annotated[PageParams, Depends(counted_page_params)],
    connection_id: Annotated[str | None, Query(max_length=64)] = None,
    kind: Annotated[str | None, Query(max_length=20)] = None,
    status: Annotated[str | None, Query(max_length=120)] = None,
    search_id: Annotated[str | None, Query(max_length=64)] = None,
    list_id: Annotated[str | None, Query(max_length=64)] = None,
) -> Page[shapes.SyncRun]:
    """Newest first."""
    binding = binding_of(connection_id=connection_id, kind=kind, status=status, search_id=search_id, list_id=list_id)
    before_id = None
    if paging.cursor is not None:
        before_id = decode_cursor(settings.secret_bytes, paging.cursor, binding).get("id")
        if not isinstance(before_id, str):
            raise invalid_cursor()
    filters = {
        "connection_id": connection_id, "search_id": search_id, "list_id": list_id, "kind": kind,
        "statuses": [part for part in (status or "").split(",") if part] or None,
    }  # fmt: skip
    rows = await store.list_runs(session, org.org_id, **filters, before_id=before_id, limit=paging.limit + 1)
    rows, more = cut(rows, paging.limit)
    names = await _provider_names(session, org.org_id, rows, offered)
    return Page[shapes.SyncRun](
        data=[_run(row, names.get(row.connection_id, "")) for row in rows],
        next_cursor=encode_cursor(settings.secret_bytes, {"id": rows[-1].id}, binding) if more else None,
        total=await store.count_runs(session, org.org_id, **filters) if paging.include_total else None,
    )


async def _own_run(session: AsyncSession, org_id: str, run_id: str, *, lock: bool = False) -> tuple[Row, str]:
    run = await store.get_run(session, org_id, run_id, lock=lock)
    if run is None:
        raise not_found()
    connection = await store.get_connection(session, org_id, run.connection_id)
    return run, connection.provider if connection is not None else ""


@router.get("/sync-runs/{run_id}", responses=error_responses("404 not_found"))
async def get_sync_run(run_id: str, session: DbSession, org: Org, principal: Reader) -> shapes.SyncRun:
    return _run(*await _own_run(session, org.org_id, run_id))


@router.get("/sync-runs/{run_id}/items", responses=error_responses("404 not_found"))
async def list_sync_items(
    run_id: str,
    session: DbSession,
    org: Org,
    principal: Reader,
    settings: Settings,
    paging: Annotated[PageParams, Depends(page_params)],
    status: Annotated[str | None, Query(max_length=120)] = None,
    object_kind: Annotated[str | None, Query(max_length=20)] = None,
) -> Page[shapes.SyncItem]:
    await _own_run(session, org.org_id, run_id)
    binding = binding_of(run_id=run_id, status=status, object_kind=object_kind)
    after_id = None
    if paging.cursor is not None:
        after_id = decode_cursor(settings.secret_bytes, paging.cursor, binding).get("id")
        if not isinstance(after_id, int):
            raise invalid_cursor()
    rows = await store.list_items(
        session, org.org_id, run_id, statuses=[part for part in (status or "").split(",") if part] or None,
        object_kind=object_kind, after_id=after_id, limit=paging.limit + 1,
    )  # fmt: skip
    rows, more = cut(rows, paging.limit)
    names = await store.lead_names(session, org.org_id, [row.lead_id for row in rows if row.lead_id])
    plain = [name for name in shapes.SyncItem.model_fields if name not in ("lead_name", "provider_credits")]
    return Page[shapes.SyncItem](
        data=[
            shapes.SyncItem(
                **{name: getattr(row, name) for name in plain},
                lead_name=names.get(row.lead_id or ""), provider_credits=float(row.provider_credits),
            )  # fmt: skip
            for row in rows
        ],
        next_cursor=encode_cursor(settings.secret_bytes, {"id": rows[-1].id}, binding) if more else None,
    )


@router.post("/sync-runs/{run_id}/retry", status_code=202, responses=error_responses("409 conflict"))
@route_policy(rate_class="export", idempotent=True)
async def retry_sync_run(
    run_id: str, request: Request, response: Response, session: DbSession, org: Org, principal: Writer, actor: AuditActor, send: SendAfterCommit
) -> shapes.SyncRun:
    """A child run holding the leads behind the failed and unknown items."""
    run, provider = await _own_run(session, org.org_id, run_id)
    if run.status not in _ENDED:
        raise ApiError(409, "conflict", "This run has not ended yet.", details={"status": run.status})
    _active(await _own_connection(session, org.org_id, run.connection_id))
    lead_ids = await store.retry_lead_ids(session, org.org_id, run_id)
    if not lead_ids:
        raise ApiError(409, "conflict", "This run has nothing to send again.")
    child, created = await store.create_run(
        session, org.org_id, run.connection_id, trigger="retry", selection={"ids": lead_ids}, options=dict(run.options or {}),
        mapping=await store.mappings(session, org.org_id, run.connection_id),
        idempotency_key=request.headers.get("Idempotency-Key"), created_by=principal.user_id, parent_run_id=run_id,
    )  # fmt: skip
    if created:
        await audit(session, actor, "push.retried", target_type="sync_run", target_id=child.id, meta={"parent": run_id})
        send(push.QUEUE, push.PLAN, SyncMessage(org_id=org.org_id, run_id=child.id))
    response.headers["Location"] = f"/api/v2/sync-runs/{child.id}"
    return _run(child, provider)


@router.post("/sync-runs/{run_id}/cancel", status_code=202, responses=error_responses("409 conflict"))
async def cancel_sync_run(run_id: str, session: DbSession, org: Org, principal: Writer, actor: AuditActor) -> shapes.SyncRun:
    """Stops before the next batch. What a batch already wrote stays written."""
    run, provider = await _own_run(session, org.org_id, run_id, lock=True)
    if run.status in _ENDED:
        raise ApiError(409, "conflict", "This run has already ended.", details={"status": run.status})
    await store.set_run(session, org.org_id, run_id, status="cancelled", finished_at=datetime.now(UTC))
    await audit(session, actor, "push.cancelled", target_type="sync_run", target_id=run_id)
    return _run(*await _own_run(session, org.org_id, run_id))
