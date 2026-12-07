"""The inbound limit classes and their defaults, with `PROSPEKTOR_RL_<CLASS>_<SCOPE>`."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from prospektor.core.ratelimit import Rate

SCOPES = ("key", "user", "org", "ip")
EXEMPT = "exempt"
UNAUTHENTICATED = "unauthenticated"

# `rate_per_minute/burst`, as the variables take it.
DEFAULTS: dict[str, dict[str, str]] = {
    "read": {"key": "300/100", "user": "600/200", "org": "1500/500"},
    "suggest": {"key": "300/100", "user": "300/100", "org": "1500/500"},
    "write": {"key": "60/30", "user": "120/60", "org": "300/100"},
    "search_submit": {"key": "10/5", "user": "10/5", "org": "20/10"},
    "estimate": {"key": "30/10", "user": "30/10", "org": "60/20"},
    "bulk": {"key": "20/10", "user": "20/10", "org": "60/20"},
    "export": {"key": "6/3", "user": "6/3", "org": "12/6"},
    "push": {"key": "6/3", "user": "6/3", "org": "12/6"},
    "enrich": {"key": "600/100", "user": "60/20", "org": "1200/200"},
    # Each request may be one model call on the platform's key.
    "ai": {"key": "30/10", "user": "30/10", "org": "120/40"},
    # A coarse guard for the whole class; the per-endpoint auth throttles are the identity service's.
    "auth": {"ip": "60/30"},
    # 5 per hour.
    "public": {"ip": "0.0834/5"},
    "webhook": {"ip": "600/200"},
    # The public page of a share link: a caller who happens to be signed in is counted too.
    "share": {"key": "60/30", "user": "60/30", "ip": "60/30"},
    UNAUTHENTICATED: {"ip": "60/30"},
    EXEMPT: {},
}


class LimitsError(ValueError):
    pass


@dataclass(frozen=True)
class Limits:
    classes: Mapping[str, Mapping[str, Rate]] = field(default_factory=dict)

    def rate(self, limit_class: str, scope: str) -> Rate | None:
        return self.classes.get(limit_class, {}).get(scope)

    def known(self, limit_class: str) -> bool:
        return limit_class in self.classes


def load_limits(environ: Mapping[str, str] | None = None) -> Limits:
    """The defaults with any `PROSPEKTOR_RL_<CLASS>_<SCOPE>` applied. A malformed value stops the start."""
    environ = environ or {}
    classes: dict[str, dict[str, Rate]] = {}
    for limit_class, scopes in DEFAULTS.items():
        classes[limit_class] = {scope: Rate.parse(value) for scope, value in scopes.items()}
        for scope in SCOPES:
            variable = f"PROSPEKTOR_RL_{limit_class.upper()}_{scope.upper()}"
            if limit_class == EXEMPT or variable not in environ:
                continue
            try:
                classes[limit_class][scope] = Rate.parse(environ[variable])
            except ValueError as error:
                raise LimitsError(f"{variable}: {error}") from None
    return Limits(classes)
