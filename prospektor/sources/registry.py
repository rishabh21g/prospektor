"""Connectors by name, refused when their declaration and their methods disagree."""

import os
from typing import Any

from prospektor.sources.base import BulkConnector
from prospektor.sources.spec import Capability, spec_problems

DISABLED_ENV = "PROSPEKTOR_SOURCES_DISABLED"
# Shipped off until their terms are confirmed. `google_places` is on, with its statement unreviewed;
# adding it to PROSPEKTOR_SOURCES_DISABLED switches it off again. The integration providers (`clay`,
# `webhook`) read the same switch (`integrations/registry.py`) and ship on.
DISABLED_BY_DEFAULT = frozenset({"foursquare_api", "prospeo"})

_BULK_METHODS = ("list_releases", "records", "validate")
_LIVE_METHODS = {
    Capability.DISCOVER: ("search", "estimate"),
    Capability.ENRICH_PLACE: ("enrich",),
    Capability.FIND_EMAIL: ("find",),
    Capability.VERIFY_EMAIL: ("verify",),
}


class InvalidConnector(Exception):
    pass


def disabled_sources() -> frozenset[str]:
    """The platform kill switch: PROSPEKTOR_SOURCES_DISABLED replaces the default list when set."""
    listed = os.environ.get(DISABLED_ENV)
    if listed is None:
        return DISABLED_BY_DEFAULT
    return frozenset(name.strip() for name in listed.split(",") if name.strip())


def _missing_methods(connector: Any) -> list[str]:
    spec = connector.spec
    if spec.kind == "bulk":
        needed = _BULK_METHODS
    else:
        needed = tuple(method for capability in spec.capabilities for method in _LIVE_METHODS.get(capability, ()))
        if spec.credential.scope == "org":
            needed += ("check",)
    return [name for name in needed if not callable(getattr(connector, name, None))]


class Registry:
    def __init__(self) -> None:
        self._connectors: dict[str, Any] = {}

    def register(self, connector: Any) -> None:
        spec = connector.spec
        problems = spec_problems(spec) + [f"no {name}() method" for name in _missing_methods(connector)]
        if spec.name in self._connectors:
            problems.append("already registered")
        if problems:
            raise InvalidConnector(f"{spec.name}: " + "; ".join(problems))
        self._connectors[spec.name] = connector

    def get(self, name: str) -> Any:
        """The connector, including a disabled one: its spec is still shown in the dashboard."""
        return self._connectors[name]

    def names(self) -> list[str]:
        return sorted(self._connectors)

    def enabled(self, name: str) -> bool:
        return name in self._connectors and name not in disabled_sources()

    def with_capability(self, capability: Capability) -> list[Any]:
        return [
            connector
            for name, connector in sorted(self._connectors.items())
            if capability in connector.spec.capabilities and self.enabled(name)
        ]

    def bulk(self) -> list[BulkConnector]:
        return [c for name, c in sorted(self._connectors.items()) if c.spec.kind == "bulk" and self.enabled(name)]


def default_registry() -> Registry:
    """The bulk connectors: what the lake ingests. `catalogue` adds the live ones."""
    from prospektor.sources.bulk.alltheplaces import AllThePlacesConnector
    from prospektor.sources.bulk.foursquare_os import FoursquareOsConnector
    from prospektor.sources.bulk.overture import OvertureConnector

    registry = Registry()
    for connector in (OvertureConnector(), FoursquareOsConnector(), AllThePlacesConnector()):
        registry.register(connector)
    return registry


def catalogue() -> Registry:
    """Every connector built so far, bulk and live: what `/sources` lists and a search may name."""
    from prospektor.sources.live.apollo import ApolloConnector
    from prospektor.sources.live.google_places import GooglePlacesConnector
    from prospektor.sources.live.prospeo import ProspeoConnector

    registry = default_registry()
    registry.register(GooglePlacesConnector())
    # Not on the disabled list: Apollo's terms allow an organisation to keep what its own account
    # returned. It runs only on an Apollo connection the organisation made itself.
    registry.register(ApolloConnector())
    # On the disabled list until its terms are confirmed; on an organisation's own key once switched on.
    registry.register(ProspeoConnector())
    return registry
