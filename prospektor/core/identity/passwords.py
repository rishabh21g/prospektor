"""Password rules and Argon2id hashing. Hashing runs in a thread, behind a semaphore."""

import asyncio
import secrets
import unicodedata

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from prospektor.core.identity.common_passwords import COMMON_PASSWORDS
from prospektor.core.identity.errors import Busy, WeakPassword
from prospektor.core.identity.settings import IdentitySettings

MIN_LENGTH = 10
MAX_LENGTH = 128
_MIN_PART = 4


def normalise(password: str) -> str:
    return unicodedata.normalize("NFKC", password)


def check_password(password: str, *, email: str, org_name: str | None = None) -> None:
    """Raise WeakPassword unless `password` passes the rules. Length only, no composition rules."""
    password = normalise(password)
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise WeakPassword(f"A password has {MIN_LENGTH} to {MAX_LENGTH} characters.")
    folded = password.casefold()
    if folded in COMMON_PASSWORDS:
        raise WeakPassword("This password is on the list of common passwords.")
    for part, name in ((email.partition("@")[0], "your email address"), (org_name or "", "the organisation name")):
        part = part.strip().casefold()
        if len(part) >= _MIN_PART and part in folded:
            raise WeakPassword(f"A password must not contain {name}.")


class Passwords:
    """Hash and verify. At most `argon2_concurrency` run at once, so a burst cannot take all memory."""

    def __init__(self, settings: IdentitySettings):
        self._hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_kib,
            parallelism=settings.argon2_parallelism,
            hash_len=32,
            salt_len=16,
        )
        self._slots = asyncio.Semaphore(settings.argon2_concurrency)
        self._wait = settings.argon2_wait_seconds
        # Verified against when the email is unknown, so that answer takes as long as a wrong password.
        self._dummy = self._hasher.hash(secrets.token_urlsafe(16))

    async def _run(self, work, *args):
        try:
            await asyncio.wait_for(self._slots.acquire(), self._wait)
        except TimeoutError:
            raise Busy() from None
        try:
            return await asyncio.to_thread(work, *args)
        finally:
            self._slots.release()

    async def hash(self, password: str) -> str:
        return await self._run(self._hasher.hash, normalise(password))

    async def verify(self, stored: str | None, password: str) -> bool:
        """`stored` None is an unknown account: the work is done all the same and the answer is no."""
        matched = await self._run(self._matches, stored or self._dummy, normalise(password))
        return matched and stored is not None

    def _matches(self, stored: str, password: str) -> bool:
        try:
            return self._hasher.verify(stored, password)
        except (VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, stored: str) -> bool:
        """True when `stored` was made with other parameters than the ones in force."""
        return self._hasher.check_needs_rehash(stored)
