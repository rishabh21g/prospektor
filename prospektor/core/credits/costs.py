"""What things cost, and the arithmetic of a reservation and a charge. Pure.

Every cost is a PLACEHOLDER pending a pricing decision; each has a `PROSPEKTOR_CREDITS_*` variable.
"""

from pydantic import BaseModel, NonNegativeInt
from pydantic_settings import BaseSettings, SettingsConfigDict

# The metrics a search is charged for, in the order a capped charge is cut.
SEARCH_METRICS = ("lead", "scored_lead", "verified_email", "found_email")


class Costs(BaseModel, frozen=True):
    """Credits per unit. A search keeps the costs in force at submit and is settled with them."""

    per_lead: NonNegativeInt = 1
    per_scored_lead: NonNegativeInt = 1
    per_verified_email: NonNegativeInt = 1
    per_found_email: NonNegativeInt = 1
    per_enrich: NonNegativeInt = 1
    per_draft: NonNegativeInt = 1  # one email drafted by the platform's model (POST /leads/{id}/draft)
    paid_calls: dict[str, NonNegativeInt] = {}  # connector name -> credits per platform-key call

    def of(self, metric: str) -> int:
        return getattr(self, f"per_{metric}")

    def unit(self, *, scoring: bool = False, verifying: bool = False, finding: bool = False) -> int:
        """What is reserved per lead. Verification and finding are allowed one address per lead."""
        return self.claim_per_lead(scoring=scoring) + (
            (self.per_verified_email if verifying else 0) + (self.per_found_email if finding else 0)
        )

    def claim_per_lead(self, *, scoring: bool = False) -> int:
        """The part of `unit` a lead uses at most once: claimed for every lead when the reservation is trimmed."""
        return self.per_lead + (self.per_scored_lead if scoring else 0)


class _Environment(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_CREDITS_", env_ignore_empty=True, extra="ignore")

    per_lead: NonNegativeInt = 1
    per_scored_lead: NonNegativeInt = 1
    per_verified_email: NonNegativeInt = 1
    per_found_email: NonNegativeInt = 1
    per_enrich: NonNegativeInt = 1
    per_draft: NonNegativeInt = 1
    paid_calls: dict[str, NonNegativeInt] = {}


class CreditSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", env_ignore_empty=True, extra="ignore")

    signup_credits: NonNegativeInt = 500


def load_costs() -> Costs:
    """The costs in force now. A cost that is not a whole number of credits, 0 or more, raises ValueError."""
    return Costs(**_Environment().model_dump())


class Units(BaseModel, frozen=True):
    """What a search produced, counted from its stored results."""

    lead: int = 0
    scored_lead: int = 0
    verified_email: int = 0
    found_email: int = 0


class Line(BaseModel, frozen=True):
    """One metric of a settlement: the API's `credits.breakdown` entry."""

    metric: str
    units: int
    unit_cost: int
    credits: int


def wanted(unit: int, limit: int | None, budget: int | None) -> int | None:
    """`min(budget, limit × unit)`, ignoring what was not given. None: hold the whole balance."""
    asked = [amount for amount in (budget, limit * unit if limit is not None else None) if amount is not None]
    return min(asked) if asked else None


def affordable_limit(reserved: int, unit: int, limit: int | None) -> int | None:
    """The lead limit a reservation pays for; the requested one when that is lower."""
    if unit == 0:
        return limit
    paid_for = reserved // unit
    return paid_for if limit is None else min(limit, paid_for)


def charge(costs: Costs, units: Units, *, cap: int, charge_leads: bool = True) -> list[Line]:
    """One line per metric with units. The total never passes `cap`: the last lines are cut first.

    `charge_leads` is False for a search cancelled with its results discarded.
    """
    lines, left = [], cap
    for metric in SEARCH_METRICS:
        count = getattr(units, metric)
        if not count or (metric == "lead" and not charge_leads):
            continue
        cost = costs.of(metric)
        credits = min(count * cost, left)
        left -= credits
        lines.append(Line(metric=metric, units=count, unit_cost=cost, credits=credits))
    return lines


def uncapped(lines: list[Line]) -> int:
    return sum(line.units * line.unit_cost for line in lines)
