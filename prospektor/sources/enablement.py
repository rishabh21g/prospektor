"""Whether a search may use a source, and under which cap.

Pure but for one read: whether the deployment set its own key for an org-scoped source.

The API asks when a search is submitted, so the caller hears at once; the worker asks again before
the first call, because the key or the acknowledgement may have gone in between.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from prospektor.core.keys import deployment_key
from prospektor.sources.budget import Cap, smaller_cap
from prospektor.sources.spec import SourceSpec

Refusal = Literal[
    "unavailable", "not_enabled", "not_acknowledged", "no_connection", "not_named", "no_cap", "month_cap"
]

REASONS: dict[Refusal, str] = {
    "unavailable": "it is switched off for the whole platform",
    "not_enabled": "it is not turned on for this organisation",
    "not_acknowledged": "an organisation owner has not accepted its current terms statement",
    "no_connection": "it has no working key",
    "not_named": "the search did not name it",
    "no_cap": "neither the organisation nor the search sets a cap on its requests",
    "month_cap": "the organisation's cap on its requests for this month is reached",
}


@dataclass(frozen=True)
class OrgSourceState:
    """What `org_sources` and its connection say about one source of one org. No row: all defaults."""

    enabled: bool | None = None  # None: the org never chose, so the connector's default applies
    acknowledgement_version: str | None = None
    connection_id: str | None = None
    connection_status: str | None = None
    settings: Mapping[str, Any] | None = None

    @property
    def connected(self) -> bool:
        return self.connection_id is not None and self.connection_status == "active"


def _number(value: Any, kind: type) -> Any:
    if value is None or isinstance(value, bool):
        return None
    try:
        return kind(str(value))
    except (ValueError, InvalidOperation):
        return None


def cap_of(limits: Mapping[str, Any] | None, calls: str, usd: str) -> Cap:
    limits = limits or {}
    return _number(limits.get(calls), int), _number(limits.get(usd), Decimal)


def search_cap(state: OrgSourceState, budget: Mapping[str, Any] | None) -> Cap:
    """The smaller of the org's setting and the search's own budget: a search lowers a cap, never raises it."""
    org = cap_of(state.settings, "max_calls_per_search", "max_usd_per_search")
    return smaller_cap(org, cap_of(budget, "max_calls", "max_usd"))


def month_room(state: OrgSourceState, month_calls: int) -> int | None:
    """Requests left this month under `max_calls_per_month`; None when the org set no monthly cap."""
    cap = _number((state.settings or {}).get("max_calls_per_month"), int)
    return None if cap is None else max(0, cap - month_calls)


def acknowledged(spec: SourceSpec, state: OrgSourceState) -> bool:
    """True when the source needs no statement, or the org's owner accepted this exact version."""
    return spec.acknowledgement is None or state.acknowledgement_version == spec.acknowledgement


def has_key(spec: SourceSpec, state: OrgSourceState) -> bool:
    """Whether the source has a key to run on: the organisation's own, or the deployment's."""
    return state.connected or deployment_key(spec.credential) is not None


def refusal(
    spec: SourceSpec,
    state: OrgSourceState,
    *,
    available: bool,
    named: bool,
    budget: Mapping[str, Any] | None = None,
    month_calls: int = 0,
    fallback_key: bool | None = None,
) -> Refusal | None:
    """Why this search may not use the source, most fundamental reason first; None when it may.

    An org-scoped source with no connection may still run on the deployment's own key
    (`fallback_key`; read from the environment when not given). Every other rule still applies."""
    org_scoped = spec.credential.scope == "org"
    if not available:
        return "unavailable"
    if not (spec.default_enabled if state.enabled is None else state.enabled):
        return "not_enabled"
    if not acknowledged(spec, state):
        return "not_acknowledged"
    if org_scoped and not state.connected:
        if not (deployment_key(spec.credential) is not None if fallback_key is None else fallback_key):
            return "no_connection"
    # A source billed to the org is never implied by a search: it is named, and it has a cap.
    if spec.cost.billed_to == "org":
        if not named:
            return "not_named"
        if search_cap(state, budget) == (None, None):
            return "no_cap"
        if month_room(state, month_calls) == 0:
            return "month_cap"
    return None
