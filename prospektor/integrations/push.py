"""A push: `sync.plan` turns a selection into items, `sync.run_batch` sends them a batch
at a time, and the run ends succeeded, partial or failed.

`prospektor-worker --queues enrich,sync … --module prospektor.integrations.push`

All state is in Postgres: a batch delivered twice re-reads its items and sends only what is unsettled.
"""

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor import tasks
from prospektor.core.crypto import KeyRing
from prospektor.core.export_file import ExportContact, ExportLead
from prospektor.core.models import Contact, Lead
from prospektor.db import get_session_factory
from prospektor.db.engine import OrgSessions, org_sessions
from prospektor.integrations import connections, mapping, ratelimit, registry
from prospektor.integrations.objects import Record, to_records
from prospektor.integrations.provider import (
    Ctx,
    ItemResult,
    LinkPair,
    MappingRule,
    OutRecord,
    Provider,
    ProviderError,
    submissions_left,
)
from prospektor.storage import exports as lead_store
from prospektor.storage import integrations as store
from prospektor.storage.lead_selection import Selection
from prospektor.storage.suppression_store import visible_leads
from prospektor.tasks import SyncMessage

logger = logging.getLogger(__name__)

QUEUE, PLAN, RUN_BATCH = "sync", "sync.plan", "sync.run_batch"
PLAN_PAGE = 1000
MAX_ATTEMPTS = 5
BACKOFF_S = (5, 20, 60, 180, 600)
BUSY_RETRY_S = 5.0
RATE_LIMIT_RETRY_S = 10.0
# A run waiting for a vendor's window looks again at least this often: a delayed message is kept a day at most.
QUOTA_RECHECK_S = 3600.0
_SITE_CRAWL = "site_crawl"
_CONNECTION_ERRORS = ("auth_expired", "missing_scope")
# A 429 slows the rest of the run: each one doubles this divisor of the provider's pace, up to here.
RATE_DIVISOR = "rate_divisor"
MAX_RATE_DIVISOR = 64

Sessions = async_sessionmaker[AsyncSession]


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass
class PushRuntime:
    sessions: Sessions
    ring: KeyRing
    providers: Mapping[str, Provider]
    public_origin: str | None = None
    now: Callable[[], datetime] = _utc_now
    max_leads: int = 50_000
    plan_page: int = PLAN_PAGE
    # Counts requests against a vendor's fixed windows. None: only the vendor's own 429 limits a push.
    limiter: ratelimit.VendorLimiter | None = None


_runtime: PushRuntime | None = None


def configure(runtime: PushRuntime | None) -> None:
    """Set what the handlers use. Tests pass their own; None forgets it."""
    global _runtime
    _runtime = runtime


def get_runtime() -> PushRuntime:
    """The worker's runtime, from the environment: the key ring that opens credentials is required."""
    global _runtime
    if _runtime is None:
        _runtime = PushRuntime(
            sessions=get_session_factory(),
            ring=KeyRing.parse(os.environ.get("PROSPEKTOR_CREDENTIALS_KEYS", "")),
            providers=registry.providers(),
            public_origin=(os.environ.get("PROSPEKTOR_PUBLIC_ORIGIN") or "").rstrip("/") or None,
            limiter=ratelimit.from_environment(),
        )
    return _runtime


def _contact(stored: ExportContact) -> Contact:
    return Contact(
        value=stored.value, source="crawl" if stored.source == _SITE_CRAWL else stored.source, page=stored.page,
        confirmed=stored.confirmed, kind=stored.kind, mx=stored.mx, verification=stored.verification,
        fetched=stored.fetched_at.astimezone(UTC).date().isoformat(),
    )  # fmt: skip


def _core(stored: ExportLead) -> Lead:
    """A stored lead as the model the mapping reads."""
    plain = stored.model_dump(include={"id", "name", "category", "address", "locality", "postcode", "region", "country",
                                       "lat", "lng", "website", "domain", "socials", "confidence", "crawl_status",
                                       "icp_score", "icp_reasons", "outreach_angle", "outreach_opener"})  # fmt: skip
    return Lead(
        **plain, source=stored.core_source or "overture",
        phones=[_contact(phone) for phone in stored.phones], emails=[_contact(email) for email in stored.emails],
    )  # fmt: skip


def _key(record: Record) -> store.Key:
    return (record.object_kind, record.record_key, record.object_key)


@dataclass
class _Run:
    """What one handler call works with: the run, its connection, its provider and scoped sessions."""

    runtime: PushRuntime
    sessions: OrgSessions
    row: Row
    connection: Row
    provider: Provider
    rules: list[MappingRule] = field(default_factory=list)

    @property
    def org_id(self) -> str:
        return self.sessions.org_id

    @property
    def policy(self) -> Any:
        own = (self.row.options or {}).get("contact_policy")
        return own or (self.connection.settings or {}).get("contact_policy") or connections.DEFAULT_CONTACT_POLICY

    def values(self, lead: ExportLead, record: Record) -> dict[str, Any]:
        origin = self.runtime.public_origin
        return mapping.source_values(
            _core(lead), record, lead_id=lead.id, search_id=lead.search_id,
            lead_url=f"{origin}/app/leads/{lead.id}" if origin else None, synced_at=self.runtime.now(),
        )  # fmt: skip

    def records(self, lead: ExportLead) -> list[Record]:
        company = self.provider.objects[0].kind
        return to_records(_core(lead), lead.place_key, self.policy, company)

    @property
    def append_only(self) -> bool:
        """A target that only appends: a record is sent to a connection once, and never on a doubt."""
        return bool(getattr(self.provider, "append_only", False))

    @property
    def resend(self) -> bool:
        return bool((self.row.options or {}).get("resend"))


async def _load(org_id: str, run_id: str, runtime: PushRuntime, *, expect: Sequence[str]) -> _Run | None:
    sessions = org_sessions(runtime.sessions, org_id)
    async with sessions() as session, session.begin():
        row = await store.get_run(session, org_id, run_id)
        if row is None or row.status not in expect:
            return None
        connection = await store.get_connection(session, org_id, row.connection_id)
    provider = runtime.providers.get(connection.provider) if connection is not None else None
    if connection is None or provider is None:
        await _end(sessions, run_id, "failed", runtime, error_code="not_found", error_message="The connection is no longer offered.")
        return None
    rules = [MappingRule.model_validate(rule) for rule in row.mapping_snapshot]
    return _Run(runtime, sessions, row, connection, provider, rules)


async def _end(sessions: OrgSessions, run_id: str, status: str, runtime: PushRuntime, **values: Any) -> None:
    async with sessions() as session, session.begin():
        await store.tally(session, sessions.org_id, run_id, now=runtime.now())
        await store.set_run(session, sessions.org_id, run_id, status=status, finished_at=runtime.now(), **values)


async def _pause(run: _Run, code: str, message: str) -> None:
    """The connection needs its owner: the run waits, and resumes when they reconnect."""
    async with run.sessions() as session, session.begin():
        await store.needs_reauth(session, run.org_id, run.connection.id, code)
        await store.set_run(session, run.org_id, run.row.id, status="paused", error_code=code, error_message=message[:300])


async def _ctx(run: _Run) -> Ctx:
    row, creds = await connections.fresh(run.sessions, run.runtime.ring, run.provider, run.connection.id, run.runtime.now())
    ctx = connections.context(run.provider, row, creds)
    if run.runtime.limiter is not None:
        run.runtime.limiter.guard(ctx.http, run.provider, row.external_account_id, ctx.settings)
    slowed = (run.row.options or {}).get(RATE_DIVISOR)
    if slowed:
        ctx.settings[RATE_DIVISOR] = slowed
    return ctx


# Planning


def _item(run: _Run, lead: ExportLead, record: Record, batch_no: int, linked: Row | None, digest: bytes) -> dict[str, Any]:
    skip = None
    if linked is not None and linked.deleted_in_target_at is not None:
        skip = "deleted_in_target"
    elif linked is not None and linked.payload_hash is not None and bytes(linked.payload_hash) == digest:
        skip = "unchanged"
    elif linked is not None and run.append_only and not run.resend:
        # It would arrive as a second row, not as a change to the first.
        skip = "already_sent"
    return {
        "run_id": run.row.id, "org_id": run.org_id, "connection_id": run.connection.id, "lead_id": lead.id,
        "record_key": record.record_key, "object_kind": record.object_kind, "object_key": record.object_key,
        "batch_no": batch_no, "payload_hash": digest, "status": "skipped" if skip else "pending", "error_code": skip,
    }  # fmt: skip


def _suppressed(run: _Run, lead: ExportLead, batch_no: int) -> dict[str, Any]:
    return {
        "run_id": run.row.id, "org_id": run.org_id, "connection_id": run.connection.id, "lead_id": lead.id,
        "record_key": lead.place_key, "object_kind": run.provider.objects[0].kind, "object_key": "",
        "batch_no": batch_no, "payload_hash": None, "status": "skipped", "error_code": "suppressed",
    }  # fmt: skip


async def _plan_page(run: _Run, session: AsyncSession, leads: list[ExportLead], planned: int) -> None:
    visible = {lead.id: lead for lead in await visible_leads(session, run.org_id, leads)}
    batch_size = run.provider.objects[0].batch_size
    per_lead = [(lead, run.records(visible[lead.id])) for lead in leads if lead.id in visible]
    linked = await store.links(session, run.org_id, run.connection.id, [_key(record) for _, records in per_lead for record in records])
    rows = []
    for offset, lead in enumerate(leads):
        batch_no = (planned + offset) // batch_size
        if lead.id not in visible:
            rows.append(_suppressed(run, lead, batch_no))
            continue
        kept = visible[lead.id]
        for record in run.records(kept):
            digest = mapping.payload_hash(run.rules, record, run.values(kept, record))
            rows.append(_item(run, kept, record, batch_no, linked.get(_key(record)), digest))
    await store.add_items(session, run.org_id, rows)


async def plan(org_id: str, run_id: str, runtime: PushRuntime | None = None) -> bool:
    """Write the run's items and send its first batch. True when there is something to send."""
    runtime = runtime or get_runtime()
    run = await _load(org_id, run_id, runtime, expect=("queued", "running"))
    if run is None:
        return False
    selection = Selection.model_validate(run.row.selection)
    async with run.sessions() as session, session.begin():
        await store.set_run(session, org_id, run_id, status="running", started_at=run.row.started_at or runtime.now())
    after, planned = None, 0
    # `limit`: the caller's "send the first N", for a target that cannot take them all.
    most = min(runtime.max_leads, int((run.row.options or {}).get("limit") or runtime.max_leads))
    while planned < most:
        async with run.sessions() as session, session.begin():
            page = min(runtime.plan_page, most - planned)
            leads, after = await lead_store.read_leads(session, org_id, selection, after=after, limit=page)
            if not leads:
                break
            await _plan_page(run, session, leads, planned)
        planned += len(leads)
    async with run.sessions() as session, session.begin():
        last = await store.last_batch(session, org_id, run_id)
        counts = await store.tally(session, org_id, run_id, now=runtime.now())
        await store.set_run(session, org_id, run_id, batches_total=0 if last is None else last + 1)
    if not counts.get("pending"):
        await _end(run.sessions, run_id, "succeeded", runtime)
        return False
    try:
        ctx = await _ctx(run)
        async with ctx.http:
            await run.provider.prepare(ctx, run.rules)
    except (ProviderError, connections.NotConnected) as error:
        await _refused(run, error, batch_no=None)
        return False
    await tasks.enqueue(QUEUE, RUN_BATCH, SyncMessage(org_id=org_id, run_id=run_id, batch_no=0))
    return True


async def preview(
    sessions: OrgSessions, connection: Row, provider: Provider, rules: list[MappingRule], selection: Selection,
    *, limit: int, runtime: PushRuntime,
) -> dict[str, Any]:  # fmt: skip
    """What a push of this selection would send, from its first page of leads. Nothing is sent or stored."""
    run = _Run(runtime, sessions, SimpleNamespace(id="", options={}), connection, provider, rules)
    async with sessions() as session, session.begin():
        leads, more = await lead_store.read_leads(session, sessions.org_id, selection, after=None, limit=runtime.plan_page)
        visible = {lead.id: lead for lead in await visible_leads(session, sessions.org_id, leads)}
        per_lead = [(lead, run.records(lead)) for lead in visible.values()]
        linked = await store.links(session, sessions.org_id, connection.id, [_key(record) for _, records in per_lead for record in records])
    skipped: dict[str, int] = {"suppressed": len(leads) - len(visible)} if len(leads) > len(visible) else {}
    will_send, records = 0, []
    for lead, lead_records in per_lead:
        for record in lead_records:
            values = run.values(lead, record)
            item = _item(run, lead, record, 0, linked.get(_key(record)), mapping.payload_hash(rules, record, values))
            if item["error_code"]:
                skipped[item["error_code"]] = skipped.get(item["error_code"], 0) + 1
                continue
            will_send += 1
            if len(records) < limit:
                payload = mapping.build_payload(rules, record, values, first_push=_key(record) not in linked)
                records.append({"lead_id": lead.id, "object_kind": record.object_kind, "payload": payload})
    notices = [f"Only the first {runtime.plan_page:,} businesses were checked."] if more is not None and len(leads) == runtime.plan_page else []
    return {
        "total": len(leads), "will_send": will_send, "records": records, "notices": notices,
        "skipped": [{"reason": reason, "count": count} for reason, count in sorted(skipped.items())],
    }  # fmt: skip


# Running a batch


def _clock(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%H:%M UTC on %d %B").replace(" 0", " ")


async def _refused(run: _Run, error: ProviderError | connections.NotConnected, *, batch_no: int | None) -> None:
    """A failure of the connection or of the target as a whole, outside any one record."""
    code = error.code
    message = error.message if isinstance(error, ProviderError) else "The connection needs to be reconnected."
    if isinstance(error, connections.NotConnected) or code in _CONNECTION_ERRORS:
        await _pause(run, code, message)
    elif code == "quota_exhausted":
        wait = error.retry_after if isinstance(error, ProviderError) else None
        if wait:
            # A window that reopens by itself: the run says when, and its batch comes back then.
            message = f"{message} It carries on at {_clock(run.runtime.now() + timedelta(seconds=wait))}."
        async with run.sessions() as session, session.begin():
            await store.set_run(session, run.org_id, run.row.id, status="paused", error_code=code, error_message=message[:300])
        if wait and batch_no is not None:
            again = SyncMessage(org_id=run.org_id, run_id=run.row.id, batch_no=batch_no)
            await tasks.enqueue(QUEUE, RUN_BATCH, again, delay=min(wait, QUOTA_RECHECK_S))
    elif batch_no is None:
        await _end(run.sessions, run.row.id, "failed", run.runtime, error_code=code, error_message=message[:300])


async def _send(run: _Run, ctx: Ctx, kind: Any, records: list[OutRecord]) -> list[ItemResult]:
    """Push, halving a batch one record of which the target refuses, down to that record."""
    try:
        return await run.provider.push(ctx, kind, records)
    except ProviderError as error:
        if error.code != "invalid_value":
            raise
        if len(records) == 1 or not error.bisectable:
            failed = ItemResult(status="failed", error_code=error.code, error_message=error.message[:300], retryable=False)
            return [failed] * len(records)
    half = len(records) // 2
    return await _send(run, ctx, kind, records[:half]) + await _send(run, ctx, kind, records[half:])


async def _record_results(run: _Run, items: Sequence[Row], results: Sequence[ItemResult]) -> None:
    async with run.sessions() as session, session.begin():
        for item, result in zip(items, results, strict=True):
            await store.settle_item(
                session, run.org_id, item.id, status=result.status, external_id=result.external_id,
                external_url=result.external_url, error_code=result.error_code, error_message=result.error_message,
                retryable=result.retryable,
            )  # fmt: skip
            if result.status in store.WRITTEN:
                await store.put_link(
                    session, run.org_id, item, status=result.status, external_id=result.external_id, external_url=result.external_url,
                    error_code=result.error_code,
                )  # fmt: skip
        taken = sum(result.status in ("created", "updated") for result in results)
        if taken and submissions_left(run.provider, run.connection.settings) is not None:
            await store.add_submissions(session, run.org_id, run.connection.id, taken)


def _out(run: _Run, lead: ExportLead, item: Row, linked: Row | None, parent_id: str | None = None) -> OutRecord | None:
    record = next((r for r in run.records(lead) if _key(r) == (item.object_kind, item.record_key, item.object_key)), None)
    if record is None:
        return None
    values = run.values(lead, record)
    first = linked is None
    return OutRecord(
        record_key=record.record_key, object_key=record.object_key,
        payload=mapping.build_payload(run.rules, record, values, first_push=first),
        own_payload=mapping.build_payload(run.rules, record, values, first_push=first, own_only=True),
        linked_id=linked.external_id if linked is not None else None, parent_id=parent_id,
    )  # fmt: skip


def _resendable(run: _Run, spec: Any, out: OutRecord | None) -> bool:
    """Whether a record a dead worker may have sent can go again without a duplicate: the
    object's upsert key, or the provider's word on this one record where it has one."""
    judge = getattr(run.provider, "resendable", None)
    return spec.supports_upsert if judge is None or out is None else bool(judge(spec.kind, out))


async def _leads_of(run: _Run, items: Sequence[Row]) -> dict[str, ExportLead]:
    lead_ids = sorted({item.lead_id for item in items if item.lead_id})
    if not lead_ids:
        return {}
    async with run.sessions() as session, session.begin():
        leads, _ = await lead_store.read_leads(session, run.org_id, Selection(ids=lead_ids), after=None, limit=len(lead_ids))
        return {lead.id: lead for lead in await visible_leads(session, run.org_id, leads)}


async def _push_kind(run: _Run, ctx: Ctx, spec: Any, items: list[Row], leads: dict[str, ExportLead]) -> dict[store.Key, str]:
    """Send one kind of object. Returns the target's id for each record written."""
    async with run.sessions() as session, session.begin():
        linked = await store.links(session, run.org_id, run.connection.id, [(i.object_kind, i.record_key, i.object_key) for i in items])
        gone = [item for item in items if item.lead_id not in leads]
        for item in gone:
            await store.settle_item(session, run.org_id, item.id, status="skipped", error_code="not_found")
        # The company each contact belongs to, as the target knows it: written earlier in this batch, or by an earlier push.
        company = run.provider.objects[0].kind
        parents = await store.links(session, run.org_id, run.connection.id, [(company, i.record_key, "") for i in items]) if spec.kind == "contact" else {}
        built = [
            (item, _out(
                run, leads[item.lead_id], item, linked.get((item.object_kind, item.record_key, item.object_key)),
                getattr(parents.get((company, item.record_key, "")), "external_id", None),
            ))
            for item in items if item not in gone
        ]  # fmt: skip
        # No upsert key in the target: what a dead worker left half-sent may be there already.
        unsure = [item for item, out in built if item.status == "sending" and not _resendable(run, spec, out)]
        for item in unsure:
            await store.settle_item(session, run.org_id, item.id, status="unknown")
    sendable = [(item, out) for item, out in built if out is not None and item not in unsure]
    written: dict[store.Key, str] = {}
    for start in range(0, len(sendable), spec.batch_size):
        chunk = sendable[start : start + spec.batch_size]
        async with run.sessions() as session, session.begin():
            await store.mark_sending(session, run.org_id, [item.id for item, _ in chunk])
        try:
            results = await _send(run, ctx, spec.kind, [out for _, out in chunk])
        except ProviderError as error:
            # `unsent`: the call never reached the target, so these are still to send (a full window).
            if run.append_only or error.unsent:
                # Such a provider raises only when nothing was taken; what it cannot know it reports `unknown`.
                async with run.sessions() as session, session.begin():
                    await store.unmark_sending(session, run.org_id, [item.id for item, _ in chunk])
            raise
        await _record_results(run, [item for item, _ in chunk], results)
        for (item, _), result in zip(chunk, results, strict=True):
            if result.external_id:
                written[(item.object_kind, item.record_key, item.object_key)] = result.external_id
    return written


async def _link(run: _Run, ctx: Ctx, items: Sequence[Row], written: dict[store.Key, str]) -> None:
    """Attach each contact written in this batch to its company."""
    company = run.provider.objects[0].kind
    contacts = [key for key in written if key[0] == "contact"]
    if not contacts:
        return
    async with run.sessions() as session, session.begin():
        known = await store.links(session, run.org_id, run.connection.id, [(company, key[1], "") for key in contacts])
    pairs = [
        LinkPair(contact_id=written[key], company_id=known[(company, key[1], "")].external_id)
        for key in contacts
        if (company, key[1], "") in known and known[(company, key[1], "")].external_id
    ]
    if pairs:
        await run.provider.link(ctx, pairs)


async def _retry_later(run: _Run, batch_no: int, error: ProviderError, items: Sequence[Row]) -> None:
    """A batch the target could not take now: later, with backoff, and failed after five tries."""
    message = SyncMessage(org_id=run.org_id, run_id=run.row.id, batch_no=batch_no)
    if error.code == "rate_limited":
        slowed = min(int((run.row.options or {}).get(RATE_DIVISOR) or 1) * 2, MAX_RATE_DIVISOR)
        async with run.sessions() as session, session.begin():
            await store.set_run(session, run.org_id, run.row.id, options=dict(run.row.options or {}) | {RATE_DIVISOR: slowed})
        await tasks.enqueue(QUEUE, RUN_BATCH, message, delay=error.retry_after or RATE_LIMIT_RETRY_S)
        return
    attempts = max((item.attempts for item in items), default=0) + 1
    if attempts < MAX_ATTEMPTS:
        await tasks.enqueue(QUEUE, RUN_BATCH, message, delay=BACKOFF_S[min(attempts, len(BACKOFF_S)) - 1])
        return
    # An append-only target that kept answering 5xx may hold the row all the same.
    status = "unknown" if run.append_only and error.code == "target_error" else "failed"
    async with run.sessions() as session, session.begin():
        await store.fail_unsent(session, run.org_id, run.row.id, batch_no, error.code, error.message, status=status)
    await _advance(run, batch_no)


async def _advance(run: _Run, batch_no: int) -> None:
    async with run.sessions() as session, session.begin():
        await store.tally(session, run.org_id, run.row.id, batches_done=batch_no + 1, now=run.runtime.now())
        last = await store.last_batch(session, run.org_id, run.row.id)
    if last is not None and batch_no < last:
        await tasks.enqueue(QUEUE, RUN_BATCH, SyncMessage(org_id=run.org_id, run_id=run.row.id, batch_no=batch_no + 1))
    else:
        await finish(run.org_id, run.row.id, run.runtime)


async def run_batch(org_id: str, run_id: str, batch_no: int, runtime: PushRuntime | None = None) -> None:
    runtime = runtime or get_runtime()
    run = await _load(org_id, run_id, runtime, expect=("running", "paused"))
    if run is None:
        return
    if run.row.status == "paused":
        # Only a run waiting for a vendor's window comes back by itself; one waiting for its owner does not.
        if run.row.error_code != "quota_exhausted":
            return
        async with run.sessions() as session, session.begin():
            if not await store.set_run(session, org_id, run_id, only_if=("paused",), status="running", error_code=None, error_message=None):
                return
    async with runtime.sessions() as guard, guard.begin():
        # Held on its own connection for the whole batch: one batch of a connection at a time.
        if not await store.lock_push(guard, org_id, run.connection.id):
            await tasks.enqueue(QUEUE, RUN_BATCH, SyncMessage(org_id=org_id, run_id=run_id, batch_no=batch_no), delay=BUSY_RETRY_S)
            return
        async with run.sessions() as session, session.begin():
            items = await store.batch_items(session, org_id, run_id, batch_no)
        try:
            if items and submissions_left(run.provider, run.connection.settings) == 0:
                raise ProviderError("quota_exhausted", "This connection has been sent all the records its target takes. Connect a new one.")
            if items:
                leads = await _leads_of(run, items)
                ctx = await _ctx(run)
                async with ctx.http:
                    written: dict[store.Key, str] = {}
                    for spec in run.provider.objects:
                        of_kind = [item for item in items if item.object_kind == spec.kind]
                        if of_kind:
                            written |= await _push_kind(run, ctx, spec, of_kind, leads)
                    await _link(run, ctx, items, written)
                async with run.sessions() as session, session.begin():
                    await store.touch(session, org_id, run.connection.id)
        except connections.NotConnected as error:
            await _refused(run, error, batch_no=batch_no)
            return
        except ProviderError as error:
            if error.code in (*_CONNECTION_ERRORS, "quota_exhausted"):
                await _refused(run, error, batch_no=batch_no)
            else:
                await _retry_later(run, batch_no, error, items)
            return
    await _advance(run, batch_no)


async def finish(org_id: str, run_id: str, runtime: PushRuntime | None = None) -> str | None:
    """Close the run: succeeded with nothing failed, failed with nothing written, partial otherwise."""
    runtime = runtime or get_runtime()
    sessions = org_sessions(runtime.sessions, org_id)
    async with sessions() as session, session.begin():
        counts = await store.count_items(session, org_id, run_id)
    failed = counts.get("failed", 0) + counts.get("unknown", 0)
    written = sum(counts.get(status, 0) for status in store.WRITTEN)
    status = "succeeded" if not failed else "partial" if written else "failed"
    await _end(sessions, run_id, status, runtime)
    return status


@tasks.task(PLAN, queue=QUEUE, message_type=SyncMessage)
async def plan_push(message: SyncMessage) -> None:
    await plan(message.org_id, message.run_id)


@tasks.task(RUN_BATCH, queue=QUEUE, message_type=SyncMessage)
async def run_push_batch(message: SyncMessage) -> None:
    await run_batch(message.org_id, message.run_id, message.batch_no)
