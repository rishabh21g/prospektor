"""Rough spend estimate before a run, so a caller can show it and ask first."""

from pydantic import BaseModel

from prospektor.ai import icp as icp_step
from prospektor.ai import outreach as outreach_step
from prospektor.ai.client import DEFAULT_MODEL, cost_usd
from prospektor.core.models import Lead

# English prose averages about four characters per token; other scripts run higher.
_CHARS_PER_TOKEN = 4
# Typical reply sizes, plus the fixed overhead a structured-output request adds.
_SCORE_OUTPUT_TOKENS = 220
_OUTREACH_OUTPUT_TOKENS = 160
_REQUEST_OVERHEAD_TOKENS = 150


class CostEstimate(BaseModel):
    model: str
    to_score: int
    to_draft: int
    input_tokens: int
    output_tokens: int
    usd: float | None  # None when the model has no known price


def _tokens(*texts: str) -> int:
    return sum(len(text) for text in texts) // _CHARS_PER_TOKEN + _REQUEST_OVERHEAD_TOKENS


def estimate_cost(
    leads: list[Lead],
    icp: str,
    offer: str | None = None,
    model: str = DEFAULT_MODEL,
    outreach: bool = True,
    outreach_share: float = 0.3,
) -> CostEstimate:
    """Expected tokens and USD to score these leads and draft outreach for a share of them.

    outreach_share is the guessed fraction of scored leads that will reach the threshold.
    """
    scorable = [lead for lead in leads if icp_step.scorable(lead)]
    score_in = sum(_tokens(icp_step._SYSTEM, icp_step.score_prompt(lead, icp)) for lead in scorable)
    draft_in = sum(
        _tokens(outreach_step._SYSTEM, outreach_step.outreach_prompt(lead, icp, offer, outreach_step.DEFAULT_TONE))
        for lead in scorable
    )
    share = outreach_share if outreach else 0.0
    input_tokens = score_in + round(draft_in * share)
    output_tokens = round(len(scorable) * (_SCORE_OUTPUT_TOKENS + _OUTREACH_OUTPUT_TOKENS * share))
    return CostEstimate(
        model=model,
        to_score=len(scorable),
        to_draft=round(len(scorable) * share),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        usd=None if (usd := cost_usd(model, input_tokens, output_tokens)) is None else round(usd, 4),
    )
