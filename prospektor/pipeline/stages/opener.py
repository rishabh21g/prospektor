"""opener: an outreach angle and opener for a lead that scored at or above the threshold."""

from prospektor.pipeline.models import AiOutcome, Search
from prospektor.pipeline.ports import Ports


async def opener(search: Search, lead_id: str, ports: Ports) -> AiOutcome:
    """A lead that already has an opener is left alone, so a retry does not pay twice."""
    lead = await ports.leads.get(search.id, lead_id)
    if lead is None or lead.outreach_opener is not None or ports.ai is None:
        return AiOutcome()
    [drafted], usage = await ports.ai.outreach(
        [lead],
        search.icp,
        offer=search.offer,
        tone=search.tone,
        threshold=search.score_threshold,
        client=ports.ai.client,
    )
    if drafted.outreach_opener is not None:
        await ports.leads.set_opener(
            search.id, lead_id, angle=drafted.outreach_angle, opener=drafted.outreach_opener
        )
    return AiOutcome(usage=usage)
