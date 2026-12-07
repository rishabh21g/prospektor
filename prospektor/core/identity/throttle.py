"""The per-endpoint auth throttles, on the shared token buckets (Redis, or the in-process floor)."""

from collections.abc import Mapping

from prospektor.core.identity.errors import Throttled
from prospektor.core.ratelimit import Bucket, Rate, RateLimiter, api_bucket_key

PER_HOUR = 1 / 60

# name -> scope -> rate. A bucket refills continuously: "5 per hour" is a burst of 5, then one every 12 minutes.
DEFAULT_RATES: Mapping[str, Mapping[str, Rate]] = {
    "login": {"ip": Rate.per_minute(10, 10)},
    "login_failed": {"ip": Rate.per_minute(30 * PER_HOUR, 30)},
    "signup": {"ip": Rate.per_minute(5 * PER_HOUR, 5)},
    "reset": {"email": Rate.per_minute(3 * PER_HOUR, 3), "ip": Rate.per_minute(10 * PER_HOUR, 10)},
    "resend": {"user": Rate.per_minute(3 * PER_HOUR, 3)},
    "invitation": {"ip": Rate.per_minute(20, 20)},
}


class Throttle:
    def __init__(self, limiter: RateLimiter, rates: Mapping[str, Mapping[str, Rate]] = DEFAULT_RATES):
        self._limiter = limiter
        self._rates = rates

    def _bucket(self, name: str, scope: str, subject: str) -> Bucket:
        return Bucket(api_bucket_key(f"auth_{name}", scope, subject), self._rates[name][scope])

    async def allowed(self, name: str, **subjects: str) -> bool:
        """Take one token from each named bucket, or from none of them."""
        buckets = [self._bucket(name, scope, subject) for scope, subject in subjects.items()]
        return (await self._limiter.take(buckets)).allowed

    async def take(self, name: str, **subjects: str) -> None:
        buckets = [self._bucket(name, scope, subject) for scope, subject in subjects.items()]
        decision = await self._limiter.take(buckets)
        if not decision.allowed:
            raise Throttled(max(1, decision.retry_after_seconds))

    async def refuse_if_spent(self, name: str, scope: str, subject: str) -> None:
        """Look without taking: refuse once the bucket holds no whole token."""
        bucket = self._bucket(name, scope, subject)
        decision = await self._limiter.take([bucket], cost=0)
        if decision.states[0].remaining < 1:
            raise Throttled(max(1, round(1 / bucket.rate.per_second)))
