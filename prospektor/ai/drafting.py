"""Drafting for a lead: its facts, the writer and the optional sequence, for the API, the CLI and the MCP server."""

import asyncio
from collections.abc import Sequence

from pydantic import BaseModel

from prospektor.ai.client import DEFAULT_CONCURRENCY, LLMClient
from prospektor.ai.facts import lead_facts, template_fields
from prospektor.ai.llm import LLMError, LLMRefused, Usage
from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE
from prospektor.ai.writer import DraftResult, SenderProfile, SequenceStep, draft_email, draft_sequence
from prospektor.core.models import Lead


class LeadDraft(BaseModel):
    result: DraftResult
    sequence: list[SequenceStep] = []
    usage: Usage = Usage()  # the draft's and the sequence's requests together
    model: str | None = None  # the model asked; None for a template written with no model


async def draft_for_lead(
    lead: Lead,
    sender: SenderProfile,
    tone: str = DEFAULT_TONE,
    client: LLMClient | None = None,
    *,
    sequence: bool = False,
    extra_facts: Sequence[str] = (),
) -> LeadDraft:
    """The sequence is asked for only after a model draft. A failed sequence is an empty one; a refused key is raised.

    `extra_facts` are what the user says they know of the business, appended to the lead's own facts."""
    facts = lead_facts(lead) + [f"Noted by the sender: {fact}" for fact in extra_facts if fact.strip()]
    result = await draft_email(facts, sender, tone, client, template=template_fields(lead))
    if not (sequence and client is not None and result.generated_by == "model"):
        return LeadDraft(result=result, usage=result.usage, model=client.model if client else None)
    try:
        steps, used = await draft_sequence(facts, sender, client, tone)
    except LLMRefused:
        raise
    except LLMError:
        steps, used = [], Usage()
    return LeadDraft(result=result, sequence=steps, usage=result.usage + used, model=client.model)


async def draft_leads(
    leads: Sequence[Lead],
    sender: SenderProfile,
    tone: str = DEFAULT_TONE,
    client: LLMClient | None = None,
    *,
    threshold: int = DEFAULT_THRESHOLD,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> tuple[dict[str, DraftResult], Usage]:
    """Drafts for the leads scored at or above `threshold` whose draft passes the gate, by lead id."""
    wanted = [lead for lead in leads if (lead.icp_score or 0) >= threshold]
    gate = asyncio.Semaphore(concurrency)

    async def one(lead: Lead) -> tuple[str, LeadDraft]:
        async with gate:
            return lead.id, await draft_for_lead(lead, sender, tone, client)

    drafted = await asyncio.gather(*(one(lead) for lead in wanted))
    used = sum((draft.usage for _, draft in drafted), Usage())
    return {lead_id: draft.result for lead_id, draft in drafted if draft.result.gate.passed}, used
