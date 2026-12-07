"""AI: an ideal-customer profile read off the org's own website, and a drafted first email for a lead.

Both work without a model: the profile is then what the home page says, and the draft a plain template
that costs nothing. The model is the platform's (`prospektor.ai.client.make_client`); its tokens go on the
org's usage counters. `api` never crawls: the website is read by `worker-enrich` (task `ai.icp_from_site`).
"""

import asyncio
import logging
import secrets
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from prospektor import tasks
from prospektor.ai import jobs
from prospektor.ai.accounting import record_step
from prospektor.ai.client import make_client
from prospektor.ai.drafting import LeadDraft, draft_for_lead
from prospektor.ai.llm import LLMClient, LLMError, Usage
from prospektor.ai.outreach import DEFAULT_TONE
from prospektor.ai.site_profile import normalised_url
from prospektor.ai.writer import SenderProfile
from prospektor.core import credits, ids
from prospektor.core.models import Lead
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import Org, get_resources, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, unavailable, validation_failed
from prospektor.interfaces.api_v2.lead_listing import shape
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.schemas.ai import DraftRequest, EmailDraft, IcpFromSiteRequest, IcpJob
from prospektor.interfaces.api_v2.transactions import org_transaction
from prospektor.storage import lead_reads
from prospektor.storage.leads import PgLeads
from prospektor.storage.redis import RedisCoordination
from prospektor.tasks import IcpJobMessage

logger = logging.getLogger(__name__)
router = APIRouter(tags=["ai"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Shared = Annotated[Resources, Depends(get_resources)]

QUEUE, TASK = "enrich", "ai.icp_from_site"
MODEL_TIMEOUT_S = 45.0
_NO_CLIENT = object()


@lru_cache
def _platform_client() -> LLMClient | None:
    return make_client()


def _client(request: Request) -> LLMClient | None:
    """The platform's model, or None. Tests put theirs, or None, on `app.state.ai_client`."""
    found = getattr(request.app.state, "ai_client", _NO_CLIENT)
    return _platform_client() if found is _NO_CLIENT else found


def _jobs(request: Request) -> jobs.Store | None:
    """Where job records live: Redis. Tests put their own on `app.state.ai_jobs`."""
    store = getattr(request.app.state, "ai_jobs", None)
    if store is not None:
        return store
    redis = get_resources(request).redis
    return RedisCoordination(redis) if redis is not None else None


def _public(job: jobs.IcpJob) -> IcpJob:
    return IcpJob.model_validate(job.model_dump(exclude={"org_id"}))


@router.post("/ai/icp-from-site", status_code=202, response_model=IcpJob, responses=error_responses())
@route_policy(rate_class="ai", idempotent=True)
async def icp_from_site(body: IcpFromSiteRequest, request: Request, org: Org, principal: Writer) -> JSONResponse:
    """Start reading the website; poll the job until `done` or `failed`. Costs no credits."""
    try:
        url = normalised_url(body.url)
    except ValueError as refused:
        raise validation_failed({"url": str(refused)}) from None
    store = _jobs(request)
    if store is None:
        raise unavailable("Reading a website is unavailable just now. Try again shortly.")
    job = jobs.IcpJob(id=ids.new_id("icp"), org_id=org.org_id, url=url, created_at=datetime.now(UTC))
    await jobs.save(store, job)
    enqueue = getattr(request.app.state, "enqueue", tasks.enqueue)
    await enqueue(QUEUE, TASK, IcpJobMessage(org_id=org.org_id, job_id=job.id))
    location = f"{request.url.path}/{job.id}"
    return JSONResponse(_public(job).model_dump(mode="json"), status_code=202, headers={"Location": location})


@router.get("/ai/icp-from-site/{job_id}", responses=error_responses("404 not_found"))
@route_policy(rate_class="read")
async def icp_job(job_id: str, request: Request, org: Org, principal: Reader) -> IcpJob:
    store = _jobs(request)
    if store is None:
        raise unavailable()
    job = await jobs.load(store, org.org_id, job_id)
    if job is None:
        raise not_found()
    return _public(job)


async def _lead(shared: Resources, org_id: str, lead_id: str) -> Lead:
    """The lead with its site text. A lead whose own site is suppressed reads as absent."""
    async with org_transaction(shared, org_id) as session:
        row = await lead_reads.get(session, org_id, lead_id)
        if row is None or not await shape(session, org_id, [row]):
            raise not_found()
        lead = await PgLeads(session, org_id).get(row.search_id, lead_id)
    if lead is None:
        raise not_found()
    return lead


def _short(balance: int, cost: int) -> ApiError:
    message = f"Not enough credits: a drafted email costs {cost} and the balance is {balance}."
    return ApiError(402, "insufficient_credits", message, details={"balance": balance, "needed": cost})


async def _drafted(lead: Lead, body: DraftRequest, client: LLMClient | None) -> LeadDraft:
    """The draft, and the sequence when asked for. A model that fails, refuses the key or is slow leaves the template."""
    sender = SenderProfile(offer=body.offer, name=body.sender_name, company=body.sender_company)
    tone = body.tone or DEFAULT_TONE
    try:
        async with asyncio.timeout(MODEL_TIMEOUT_S):
            return await draft_for_lead(lead, sender, tone, client, sequence=body.sequence)
    except (LLMError, TimeoutError) as error:
        logger.warning("drafting for %s fell back to the template (%s)", lead.id, type(error).__name__)
    return await draft_for_lead(lead, sender, tone, None)


@router.post("/leads/{lead_id}/draft", responses=error_responses("402 insufficient_credits", "404 not_found"))
@route_policy(rate_class="ai", idempotent=True)
async def draft_lead_email(lead_id: str, body: DraftRequest, org: Org, principal: Writer, shared: Shared, request: Request) -> EmailDraft:
    """A first email grounded in what is known of the lead, with the gate's verdict. Not sent anywhere."""
    client = _client(request)
    per_draft = credits.load_costs().per_draft if client is not None else 0
    most = per_draft * (2 if body.sequence else 1)
    lead = await _lead(shared, org.org_id, lead_id)
    if most:
        async with org_transaction(shared, org.org_id) as session:
            if (held := await credits.balance(session, org.org_id)).balance < most:
                raise _short(held.balance, most)
    drafted = await _drafted(lead, body, client)
    result, steps = drafted.result, drafted.sequence
    due = (per_draft if result.generated_by == "model" else 0) + (per_draft if steps else 0)
    charged = await _settle(shared, org.org_id, principal, lead_id, due, client, drafted.usage)
    draft = result.draft
    return EmailDraft(
        lead_id=lead_id, subject=draft.subject, body=draft.body, facts_used=draft.facts_used,
        gate=result.gate.model_dump(), generated_by=result.generated_by,
        model=client.model if client is not None and result.generated_by == "model" else None,
        sequence=[step.model_dump() for step in steps], credits_charged=charged,
    )  # fmt: skip


async def _settle(
    shared: Resources, org_id: str, principal: Principal, lead_id: str, due: int, client: LLMClient | None, used: Usage
) -> int:
    """Charge what the model wrote and count it, in one short transaction. Returns the credits charged."""
    now = datetime.now(UTC)
    actor: dict[str, Any] = {"actor_type": "api_key" if principal.kind == "api_key" else "user", "actor_id": principal.actor_id}
    async with org_transaction(shared, org_id) as session:
        try:
            charged = await credits.charge_draft(session, org_id, lead_id, cost=due, request_id=secrets.token_hex(12), **actor)
        except credits.InsufficientCredits as short:
            # A concurrent request spent the credits: the draft is discarded.
            raise _short(short.balance, due) from None
        await credits.record_usage(session, org_id, {"drafts": 1}, api_key_id=principal.key_id or "", day=now.date())
        if charged:
            await credits.record_usage(session, org_id, {"credits_spent": charged}, day=now.date())
        if client is not None:
            await record_step(session, org_id, "draft", client.provider, client.model, used, day=now.date())
    return charged
