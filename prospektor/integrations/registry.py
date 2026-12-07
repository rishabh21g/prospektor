"""The providers this deployment offers: the only place one is named.

A provider without its app credentials in the environment is not offered, so the framework can ship
before a vendor has approved the app.
"""

import os
from collections.abc import Mapping

from prospektor.integrations.provider import Capability, Provider
from prospektor.integrations.providers import apollo
from prospektor.integrations.providers.clay import Clay
from prospektor.integrations.providers.hubspot import HubSpot
from prospektor.integrations.providers.webhook import Webhook
from prospektor.sources.registry import DISABLED_BY_DEFAULT

DISABLED_ENV = "PROSPEKTOR_SOURCES_DISABLED"


def _disabled(env: Mapping[str, str]) -> set[str]:
    """The platform switch, read as the sources registry reads it: unset is the default list, set replaces it."""
    listed = env.get(DISABLED_ENV)
    if listed is None:
        return set(DISABLED_BY_DEFAULT)
    return {name.strip() for name in listed.split(",") if name.strip()}


def pull_scopes(env: Mapping[str, str] | None = None) -> dict[str, tuple[str, ...]]:
    """The providers with a daily poll, and the scopes it needs. Read from the classes: the scheduler
    holds no app credentials."""
    env = os.environ if env is None else env
    polled = {provider.name: provider.auth.pull_scopes for provider in (HubSpot,) if Capability.PULL in provider.capabilities}
    return {name: scopes for name, scopes in polled.items() if name not in _disabled(env)}


def _setting(env: Mapping[str, str], name: str) -> str | None:
    return env.get(f"PROSPEKTOR_{name}") or None


def providers(env: Mapping[str, str] | None = None) -> dict[str, Provider]:
    env = os.environ if env is None else env
    disabled = _disabled(env)
    offered: dict[str, Provider] = {}
    client_id, client_secret = _setting(env, "HUBSPOT_CLIENT_ID"), _setting(env, "HUBSPOT_CLIENT_SECRET")
    if client_id and client_secret:
        offered[HubSpot.name] = HubSpot(client_id, client_secret)
    client_id, client_secret = _setting(env, "APOLLO_CLIENT_ID"), _setting(env, "APOLLO_CLIENT_SECRET")
    if client_id and client_secret:
        # The pasted-key mode stays off unless PROSPEKTOR_APOLLO_AUTH_MODES lists `api_key`.
        key_mode = "api_key" in apollo.auth_modes(env)
        offered[apollo.Apollo.name] = apollo.Apollo(client_id, client_secret, scopes=apollo.scopes_from(env), key_mode=key_mode)
    # Clay and the generic webhook need no app of ours; PROSPEKTOR_SOURCES_DISABLED switches either off.
    offered[Clay.name] = Clay()
    offered[Webhook.name] = Webhook()
    return {name: provider for name, provider in offered.items() if name not in disabled}
