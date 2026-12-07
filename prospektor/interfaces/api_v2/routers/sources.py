"""Sources: the catalogue of connectors with this organisation's state.

A source that runs on the organisation's own key (Google Places) needs three things before a search
may name it: an owner's acceptance of its statement, a key that works, and to be turned on. The key
is sealed on the way in and never returned. The purge is accepted here and done by `source.purge`
on `worker-enrich` (`prospektor/workers/source_purge.py`).
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.audit import audit
from prospektor.core.crypto import DecryptError, KeyRing
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import (
    AuditActor,
    DbSession,
    Org,
    get_resources,
    require_owner,
    require_role,
    require_scope,
)
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.schemas import sources as shapes
from prospektor.sources.acknowledgements import text_of
from prospektor.sources.credentials import hint_of, open_key, seal_key
from prospektor.sources.enablement import OrgSourceState, acknowledged, has_key
from prospektor.sources.errors import SourceError, SourceRejected
from prospektor.sources.registry import Registry, catalogue
from prospektor.sources.spec import SourceSpec
from prospektor.storage import integrations as connection_store
from prospektor.storage import org_sources as store
from prospektor.storage import source_purge
from prospektor.tasks.messages import Message

logger = logging.getLogger(__name__)
router = APIRouter(tags=["sources"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Admin = Annotated[Principal, Depends(require_role("admin"))]
Owner = Annotated[Principal, Depends(require_owner("source.acknowledge"))]

PURGE_QUEUE, PURGE_TASK = "sync", "source.purge"
# A purge that has waited this long was lost with its message: another may start.
PURGE_STALE = timedelta(minutes=15)
CAPS = ("max_calls_per_search", "max_calls_per_month", "max_usd_per_search")

_LABELS = {
    "overture": ("Overture Maps", "Open places data from the Overture Maps Foundation, refreshed about monthly."),
    "foursquare_os": ("Foursquare Open Source Places", "Foursquare's open places dataset."),
    "alltheplaces": ("AllThePlaces", "Branch locations read from the store locators of chains."),
    "google_places": (
        "Google Places",
        "Google's business listings, fetched with your own Google Maps Platform key and billed to you by Google. "
        "Storing and exporting this data is not permitted by Google's terms.",
    ),
    "apollo": (
        "Apollo",
        "Company details for a lead's domain and, for a search that keeps personal addresses, one named person "
        "there, from your own Apollo account and paid in your Apollo credits. Apollo's terms allow these results "
        "for your organisation's own use only.",
    ),
}
_KEY_FIELD = shapes.CredentialField(name="api_key", label="API key", secret=True)
_UNAVAILABLE = "Not available yet. We are confirming this provider's terms."
# Google Places is unavailable only when an operator has switched it off.
_UNAVAILABLE_FOR = {"google_places": "Not available at the moment. We have switched this source off."}
_REJECTED = "source_rejected"


class PurgeMessage(Message):
    """`source.purge`: the worker's own message, declared again here so the API imports no worker module."""

    source: str
    purge_id: str


def registry(request: Request) -> Registry:
    """The connectors this deployment knows. Tests put their own on `app.state.sources`."""
    state = request.app.state
    if getattr(state, "sources", None) is None:
        state.sources = catalogue()
    return state.sources


def key_ring(request: Request) -> KeyRing:
    shared = get_resources(request)
    return shared.key_ring or shared.settings.key_ring()


def check_client(request: Request) -> Any:
    """The HTTP client a key is tested with; None lets the connector open its own. Tests set one."""
    return getattr(request.app.state, "source_http", None)


Sources = Annotated[Registry, Depends(registry)]
Ring = Annotated[KeyRing, Depends(key_ring)]
CheckClient = Annotated[Any, Depends(check_client)]


def _connector(known: Registry, name: str) -> Any:
    if name not in known.names():
        raise not_found()
    return known.get(name)


def _org_scoped(spec: SourceSpec) -> bool:
    return spec.credential.scope == "org"


def _shares_connection(connector: Any) -> bool:
    """True for a source that runs on the organisation's connection to the same provider under
    Integrations, and so takes no key of its own."""
    return bool(getattr(connector, "shares_connection", False))


def _connection(held: Row | None) -> shapes.SourceConnection | None:
    if held is None:
        return None
    return shapes.SourceConnection(
        id=held.id, configured=held.status != "disconnected", status=held.status, hint=held.credentials_hint,
        updated_at=held.updated_at, updated_by=held.created_by,
    )  # fmt: skip


def _acknowledgement(spec: SourceSpec, row: Row | None, available: bool) -> shapes.SourceAcknowledgement:
    statement = text_of(spec.acknowledgement)
    recorded = row.acknowledgement_version if row is not None else None
    return shapes.SourceAcknowledgement(
        required=spec.acknowledgement is not None,
        version=spec.acknowledgement,
        # A statement is shown only where the source can be used.
        text=statement.text if statement and available else None,
        current=spec.acknowledgement is not None and recorded == spec.acknowledgement,
        acknowledged_at=row.acknowledged_at if row is not None else None,
        acknowledged_by=row.acknowledged_by if row is not None else None,
    )


def _status(spec: SourceSpec, state: OrgSourceState, held: Row | None) -> tuple[str, str | None]:
    if not _org_scoped(spec):
        return "ok", None
    if held is not None and held.status == "needs_reauth":
        return "error", "The provider refused the key. Replace it, or test it again."
    if not state.connected or not acknowledged(spec, state):
        return "unconfigured", None
    return "ok", None


def shape(known: Registry, name: str, row: Row | None, held: Row | None) -> shapes.Source:
    spec: SourceSpec = known.get(name).spec
    state = store.state_of(row, held)
    available = known.enabled(name)
    label, description = _LABELS.get(name, (name.replace("_", " ").capitalize(), ""))
    status, last_error = _status(spec, state, held)
    return shapes.Source(
        name=name,
        label=label,
        description=description,
        kind=spec.kind,
        capabilities=sorted(capability.value for capability in spec.capabilities),
        countries=sorted(spec.countries) if spec.countries is not None else None,
        credential_scope=spec.credential.scope,
        credential_fields=[_KEY_FIELD] if _org_scoped(spec) and not _shares_connection(known.get(name)) else [],
        available=available,
        unavailable_reason=None if available else _UNAVAILABLE_FOR.get(name, _UNAVAILABLE),
        default_enabled=spec.default_enabled,
        enabled=available and (spec.default_enabled if state.enabled is None else state.enabled),
        settings=dict(state.settings or {}),
        connection=_connection(held) if _org_scoped(spec) else None,
        acknowledgement=_acknowledgement(spec, row, available),
        status=status,
        last_error=last_error,
        licence=shapes.SourceLicence(**spec.licence.model_dump()),
    )


async def _one(session: AsyncSession, org_id: str, known: Registry, name: str) -> shapes.Source:
    row = await store.get(session, org_id, name)
    held = await store.connection(session, org_id, row.connection_id if row is not None else None)
    return shape(known, name, row, held)


def _available(known: Registry, name: str) -> None:
    if not known.enabled(name):
        raise ApiError(409, "source_unavailable", _UNAVAILABLE_FOR.get(name, _UNAVAILABLE))


@router.get("/sources")
async def list_sources(session: DbSession, org: Org, principal: Reader, known: Sources) -> shapes.Sources:
    rows = await store.listed(session, org.org_id)
    held = await store.connections(session, org.org_id)
    return shapes.Sources(data=[shape(known, name, rows.get(name), held.get(name)) for name in known.names()])


@router.get("/sources/{name}", responses=error_responses("404 not_found"))
async def get_source(name: str, session: DbSession, org: Org, principal: Reader, known: Sources) -> shapes.Source:
    _connector(known, name)
    return await _one(session, org.org_id, known, name)


def _settings(spec: SourceSpec, sent: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """The caps as they will be stored: a sent `null` removes one. Raises `422` for anything else."""
    problems: dict[str, str] = {}
    merged = dict(current)
    for key, value in sent.items():
        if key not in CAPS or not _org_scoped(spec):
            problems[f"settings.{key}"] = "is not a setting of this source"
        elif value is None:
            merged.pop(key, None)
        elif isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
            problems[f"settings.{key}"] = "must be a number, zero or more"
        elif key != "max_usd_per_search" and not float(value).is_integer():
            problems[f"settings.{key}"] = "must be a whole number"
        else:
            merged[key] = value if key == "max_usd_per_search" else int(value)
    if problems:
        raise validation_failed(problems)
    return merged


@router.patch(
    "/sources/{name}",
    responses=error_responses("403 source_not_acknowledged", "409 source_unavailable", "409 conflict"),
)
async def update_source(
    name: str, body: shapes.SourceUpdate, session: DbSession, org: Org, principal: Admin, actor: AuditActor, known: Sources
) -> shapes.Source:
    """Turn a source on or off, or set its caps. A source on the organisation's key needs its statement accepted and a working key first."""
    connector = _connector(known, name)
    spec: SourceSpec = connector.spec
    row = await store.get(session, org.org_id, name)
    held = await store.connection(session, org.org_id, row.connection_id if row is not None else None)
    changes: dict[str, Any] = {}
    if body.connection_id is not None:
        if not _shares_connection(connector):
            raise validation_failed({"connection_id": "this source takes its key through PUT /sources/{name}/credentials"})
        _available(known, name)
        held = await store.connection(session, org.org_id, body.connection_id)
        if held is None or held.provider != spec.credential.provider or held.status != "active":
            raise validation_failed({"connection_id": f"is not an active {spec.credential.provider} connection of this organisation"})
        changes["connection_id"] = held.id
    state = store.state_of(row, held)
    if "connection_id" in changes:
        state = OrgSourceState(
            enabled=state.enabled, acknowledgement_version=state.acknowledgement_version,
            connection_id=held.id, connection_status=held.status, settings=state.settings,
        )  # fmt: skip
    if body.settings is not None:
        changes["settings"] = _settings(spec, body.settings, dict(state.settings or {}))
    if body.enabled is not None:
        if not _org_scoped(spec):
            # A search reads every ingested open source whatever this says, so nothing is stored that would not hold.
            raise ApiError(409, "conflict", "Open sources cannot be turned on or off for one organisation yet.")
        if body.enabled:
            _available(known, name)
            if not acknowledged(spec, state):
                raise ApiError(403, "source_not_acknowledged", "An organisation owner must accept this source's statement first.")
            if not has_key(spec, state):
                missing = "Connect the provider under Integrations and send its `connection_id` first." if _shares_connection(connector) else "Add a working key for this source first."
                raise ApiError(409, "conflict", missing)
        changes["enabled"] = body.enabled
    if changes:
        await store.save(session, org.org_id, name, default_enabled=spec.default_enabled, **changes)
        await audit(session, actor, "source.updated", target_type="source", target_id=name, meta={"changed": sorted(changes)})
    return await _one(session, org.org_id, known, name)


async def _test(connector: Any, key: str, http: Any) -> str | None:
    """None when the provider serves the key, else its refusal. Raises `503` when it cannot be asked."""
    try:
        await connector.check(key, http)
    except SourceRejected as refused:
        return str(refused)
    except SourceError as failed:
        raise ApiError(503, "unavailable", f"The key could not be tested: {failed}") from None
    return None


@router.put(
    "/sources/{name}/credentials",
    responses=error_responses("422 validation_failed", "409 source_unavailable", "409 conflict"),
)
async def put_credentials(
    name: str,
    body: shapes.SourceCredentials,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    known: Sources,
    ring: Ring,
    http: CheckClient,
) -> shapes.Source:
    """Test the key with the provider, seal it, and turn the source on. The key is never returned."""
    connector = _connector(known, name)
    spec: SourceSpec = connector.spec
    if not _org_scoped(spec):
        raise validation_failed({"credentials": "this source does not take a key from an organisation"})
    if _shares_connection(connector):
        raise ApiError(409, "conflict", "This source uses the organisation's connection under Integrations: send its `connection_id` to PATCH /sources/{name}.")
    _available(known, name)
    key = (body.credentials.get(_KEY_FIELD.name) or "").strip()
    if set(body.credentials) != {_KEY_FIELD.name} or not key:
        raise validation_failed({"credentials": f"send exactly `{_KEY_FIELD.name}`"})
    row = await store.get(session, org.org_id, name)
    if not acknowledged(spec, store.state_of(row, None)):
        # No call is made with a key before the owner has accepted what using it means.
        raise ApiError(409, "conflict", "An organisation owner must accept this source's statement before a key is added.")
    refused = await _test(connector, key, http)
    if refused:
        raise validation_failed({f"credentials.{_KEY_FIELD.name}": refused})
    held = await store.key_connection(session, org.org_id, name)
    connection_id = held.id if held is not None else ids.new_id("conn")
    sealed = seal_key(ring, connection_id, org.org_id, name, key)
    if held is None:
        label = _LABELS.get(name, (name, ""))[0]
        await store.add_key(session, org.org_id, name, connection_id, sealed, hint=hint_of(key), label=label, user_id=principal.user_id)
    else:
        await store.replace_key(session, org.org_id, connection_id, sealed, hint=hint_of(key))
    await store.save(session, org.org_id, name, default_enabled=spec.default_enabled, connection_id=connection_id, enabled=True)
    await audit(session, actor, "source.key_saved", target_type="source", target_id=name, meta={"connection_id": connection_id, "replaced": held is not None})
    return await _one(session, org.org_id, known, name)


@router.delete("/sources/{name}/credentials", status_code=204)
async def delete_credentials(
    name: str, session: DbSession, org: Org, principal: Admin, actor: AuditActor, known: Sources
) -> Response:
    """Delete the key and turn the source off. What it already fetched stays until it is purged."""
    connector = _connector(known, name)
    spec: SourceSpec = connector.spec
    if _shares_connection(connector):
        # The connection is the integration's: the source lets go of it and is turned off, nothing is disconnected.
        row = await store.get(session, org.org_id, name)
        if row is not None and row.connection_id is not None:
            await store.save(session, org.org_id, name, default_enabled=spec.default_enabled, connection_id=None, enabled=False)
            await audit(session, actor, "source.key_deleted", target_type="source", target_id=name, meta={"connection_id": row.connection_id})
        return Response(status_code=204)
    held = await store.key_connection(session, org.org_id, name)
    if held is not None:
        await connection_store.disconnect(session, org.org_id, held.id)
        await store.save(session, org.org_id, name, default_enabled=spec.default_enabled, connection_id=None, enabled=False)
        await audit(session, actor, "source.key_deleted", target_type="source", target_id=name, meta={"connection_id": held.id})
    return Response(status_code=204)


@router.post("/sources/{name}/test", responses=error_responses("409 conflict"))
async def test_source(
    name: str, session: DbSession, org: Org, principal: Admin, known: Sources, ring: Ring, http: CheckClient
) -> shapes.SourceTest:
    """One minimal call to the provider with the stored key."""
    connector = _connector(known, name)
    if _shares_connection(connector):
        raise ApiError(409, "conflict", "This source has no key of its own: test its connection under Integrations.")
    held = await store.key_connection(session, org.org_id, name)
    if held is None:
        raise ApiError(409, "conflict", "This source has no key to test.")
    try:
        key = open_key(ring, held)
    except (DecryptError, ValueError):
        logger.error("the stored key of %s could not be opened for %s", name, org.org_id)
        raise ApiError(409, "conflict", "The stored key cannot be read. Add it again.") from None
    refused = await _test(connector, key, http)
    await store.checked(session, org.org_id, held.id, error_code=_REJECTED if refused else None)
    return shapes.SourceTest(ok=refused is None, message=refused or "The provider accepted the key.", checked_at=datetime.now(UTC))


@router.post(
    "/sources/{name}/acknowledge",
    responses=error_responses("403 owner_required", "422 validation_failed", "409 source_unavailable"),
)
async def acknowledge_source(
    name: str, body: shapes.SourceAcknowledge, session: DbSession, org: Org, principal: Owner, actor: AuditActor, known: Sources
) -> shapes.Source:
    """Record that this owner accepted the source's current statement: who, when, which version, from where."""
    spec: SourceSpec = _connector(known, name).spec
    if spec.acknowledgement is None:
        raise validation_failed({"acknowledgement_version": "this source has no statement to accept"})
    _available(known, name)
    if body.accepted is not True:
        raise validation_failed({"accepted": "must be true"})
    if body.acknowledgement_version != spec.acknowledgement:
        raise validation_failed({"acknowledgement_version": f"the current statement is `{spec.acknowledgement}`"})
    await store.acknowledge(
        session, org.org_id, name, default_enabled=spec.default_enabled,
        user_id=principal.user_id or "", version=spec.acknowledgement, ip=actor.ip, now=datetime.now(UTC),
    )  # fmt: skip
    await audit(session, actor, "source.acknowledged", target_type="source", target_id=name, meta={"version": spec.acknowledgement})
    return await _one(session, org.org_id, known, name)


def _purge_run(row: Row | None) -> shapes.SourcePurgeRun | None:
    last = row.last_purge if row is not None else None
    return shapes.SourcePurgeRun.model_validate(last) if last else None


@router.get("/sources/{name}/purge", responses=error_responses("404 not_found"))
async def purge_state(name: str, session: DbSession, org: Org, principal: Reader, known: Sources) -> shapes.SourcePurgeState:
    """What a purge would remove now, and how the latest one went."""
    _connector(known, name)
    values, leads = await source_purge.tagged(session, org.org_id, name)
    row = await store.get(session, org.org_id, name)
    return shapes.SourcePurgeState(tagged_values=values, tagged_leads=leads, last_purge=_purge_run(row))


@router.post("/sources/{name}/purge", status_code=202, responses=error_responses("409 conflict"))
@route_policy(idempotent=True)
async def purge_source(
    name: str,
    body: shapes.SourcePurgeRequest,
    session: DbSession,
    org: Org,
    principal: Admin,
    actor: AuditActor,
    known: Sources,
    send: SendAfterCommit,
) -> shapes.SourcePurgeAccepted:
    """Delete every value this organisation holds from the source. It works whether or not the source is still on."""
    spec: SourceSpec = _connector(known, name).spec
    if not _org_scoped(spec):
        raise validation_failed({"name": "only a source on the organisation's own key can be purged"})
    if body.confirm is not True:
        raise validation_failed({"confirm": "must be true"})
    now = datetime.now(UTC)
    purge_id = ids.new_id("purge")
    queued = {"id": purge_id, "status": "queued", "started_at": now.isoformat()}
    started = await store.begin_purge(
        session, org.org_id, name, queued, default_enabled=spec.default_enabled, stale_before=now - PURGE_STALE
    )
    if not started:
        raise ApiError(409, "conflict", "A purge of this source is already running.")
    await audit(session, actor, "source.purge_requested", target_type="source", target_id=name, meta={"purge_id": purge_id})
    send(PURGE_QUEUE, PURGE_TASK, PurgeMessage(org_id=org.org_id, source=name, purge_id=purge_id))
    return shapes.SourcePurgeAccepted(purge_id=purge_id)
