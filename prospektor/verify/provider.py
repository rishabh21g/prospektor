from typing import Protocol

# What a verifier can say about an address. "ok" is the only one it vouches for.
STATUSES = ("ok", "catch_all", "invalid", "disposable", "unknown")
ACCEPTED = "ok"


class MissingVerifierKey(RuntimeError):
    pass


class VerifierError(Exception):
    """One lookup failed. retry marks failures worth a second attempt (timeouts, 5xx, rate limits)."""

    def __init__(self, message: str, retry: bool = False):
        super().__init__(message)
        self.retry = retry


class VerifierRejected(VerifierError):
    """The account cannot verify anything (bad key, no credits, blocked IP), so further calls are pointless."""


class Verifier(Protocol):
    name: str

    async def verify(self, email: str) -> str:
        """One of STATUSES. Raises VerifierError when the provider gave no answer."""
        ...

    async def aclose(self) -> None: ...
