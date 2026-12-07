"""Provider keys and provider chains, read from the environment.

A key is `PROSPEKTOR_<NAME>` with the unprefixed name as a fallback. A chain variable is `auto` (every
provider with a key, cheapest first) or a comma list that picks the providers and their order.
"""

import os

AUTO = "auto"


def provider_key(env_var: str) -> str | None:
    """`PROSPEKTOR_<NAME>` first, the unprefixed name as a fallback. Empty reads as unset."""
    return os.environ.get(env_var) or os.environ.get(env_var.removeprefix("PROSPEKTOR_")) or None


def deployment_key(credential: object) -> str | None:
    """The deployment's own key for a source (`CredentialSpec.env_var`, then its aliases), or None.

    For an org-scoped source it is the fallback: an organisation's own key, when it has one, wins.
    """
    env_var = getattr(credential, "env_var", None)
    if not env_var:
        return None
    aliases = getattr(credential, "env_aliases", ())
    return provider_key(env_var) or next((os.environ[name] for name in aliases if os.environ.get(name)), None)


def requested(env_var: str) -> list[str] | None:
    """The providers a chain variable names, in its order. None for `auto`, unset or empty."""
    raw = os.environ.get(env_var, "").strip()
    if not raw or raw.lower() == AUTO:
        return None
    return list(dict.fromkeys(name.strip().lower() for name in raw.split(",") if name.strip()))
