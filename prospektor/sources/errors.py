"""What a connector raises, and what its caller does about each."""


class SourceError(Exception):
    """One call failed. `retry` marks failures worth another attempt (timeouts, 429, 5xx)."""

    def __init__(self, message: str, *, retry: bool = True, retry_after_s: float | None = None):
        super().__init__(message)
        self.retry = retry
        self.retry_after_s = retry_after_s


class SourceRejected(Exception):
    """The credential cannot be used (bad or revoked key, quota gone, blocked IP): stop calling this source."""


class SourceBudgetExceeded(Exception):
    """The per-search request or spend cap was reached: stop this source, keep what it returned."""


class SourceUnavailable(Exception):
    """A bulk source has no usable release for the country: leave it out of the plan."""


class OrgScopedData(Exception):
    """Customer-key data was handed to a shared writer. Always a bug in the caller."""
