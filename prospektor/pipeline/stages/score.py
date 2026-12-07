"""score: one lead against the ideal-customer description."""

from prospektor.core.models import Lead
from prospektor.pipeline.models import AiOutcome, Search
from prospektor.pipeline.ports import Ports
from prospektor.verify.run import only_accepted

HEURISTIC_MODEL = "heuristic"  # what `ai_model` says of a score no model gave


def _as_delivered(search: Search, lead: Lead) -> Lead:
    """The lead as finalize will leave it: a lead with no way to reach it is not worth scoring."""
    return only_accepted([lead])[0] if search.only_verified else lead


async def score(search: Search, lead_id: str, ports: Ports) -> AiOutcome:
    """A lead already scored is left alone, so a retry does not pay for the same call twice.

    The model's personalisation note is kept as the lead's outreach angle until an opener replaces it.
    """
    lead = await ports.leads.get(search.id, lead_id)
    if lead is None or lead.icp_score is not None or ports.ai is None:
        return AiOutcome()
    offered = {"offer": search.offer} if search.offer else {}
    [scored], usage = await ports.ai.score([_as_delivered(search, lead)], search.icp, client=ports.ai.client, **offered)
    if scored.icp_score is not None:
        by_model = getattr(usage, "done", 1) > 0
        await ports.leads.set_score(
            search.id,
            lead_id,
            score=scored.icp_score,
            reasons=scored.icp_reasons,
            signals=scored.icp_signals,
            model=getattr(usage, "model", None) if by_model else HEURISTIC_MODEL,
        )
        if scored.outreach_angle and lead.outreach_angle is None and lead.outreach_opener is None:
            await ports.leads.set_opener(search.id, lead_id, angle=scored.outreach_angle, opener=None)
    return AiOutcome(usage=usage)
