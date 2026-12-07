"""Emails and domains that must never appear in output.

Only SHA-256 hashes of the normalised values are stored, so the file does not
itself become a list of the addresses people asked to be removed from.
"""

import hashlib
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from prospektor.core.emails import email_domain
from prospektor.core.normalize import clean_url, domain_of

FILE_NAME = "suppression.txt"
_DOMAIN_RE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def normalise(value: str) -> tuple[str, str]:
    """('email' | 'domain', normalised value). Raises ValueError for anything else."""
    text = value.strip().lower()
    if "@" in text.lstrip("@"):
        local, _, domain = text.rpartition("@")
        if local and "@" not in local and not re.search(r"\s", local) and _DOMAIN_RE.fullmatch(domain):
            return "email", text
        raise ValueError(f"Not an email address or domain: {value!r}")
    # Accept '@example.com', 'https://www.example.com/contact' and 'example.com' alike.
    host = text.lstrip("@").split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0].strip(".")
    host = host.removeprefix("www.")
    if not _DOMAIN_RE.fullmatch(host):
        raise ValueError(f"Not an email address or domain: {value!r}")
    # 'com.au' or 'facebook.com' would silently remove thousands of unrelated businesses.
    if not domain_of(host):
        raise ValueError(f"{host!r} is shared by many businesses, so it cannot be suppressed as a whole")
    return "domain", host


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _parents(host: str) -> list[str]:
    """The host and each parent domain, so 'smile.com.au' also covers 'mail.smile.com.au'."""
    labels = host.lower().strip(".").split(".")
    return [".".join(labels[start:]) for start in range(len(labels) - 1)]


class Suppression:
    """A flat file of '<kind> <sha256>' lines under the Prospektor home."""

    def __init__(self, home: Path):
        self._path = home / FILE_NAME
        self._entries: set[tuple[str, str]] = set()
        if self._path.exists():
            for line in self._path.read_text(encoding="utf-8").splitlines():
                kind, _, digest = line.strip().partition(" ")
                if kind in ("email", "domain") and digest:
                    self._entries.add((kind, digest))

    def __len__(self) -> int:
        return len(self._entries)

    def entries(self) -> list[tuple[str, str]]:
        return sorted(self._entries)

    def add(self, value: str) -> tuple[str, bool]:
        """Returns the kind, and False if the value was already listed."""
        kind, normalised = normalise(value)
        entry = (kind, _hash(normalised))
        if entry in self._entries:
            return kind, False
        self._entries.add(entry)
        self._save()
        return kind, True

    def remove(self, value: str) -> tuple[str, bool]:
        """Returns the kind, and False if the value was not listed."""
        kind, normalised = normalise(value)
        entry = (kind, _hash(normalised))
        if entry not in self._entries:
            return kind, False
        self._entries.discard(entry)
        self._save()
        return kind, True

    def _save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        partial = self._path.with_suffix(".tmp")
        partial.write_text("".join(f"{kind} {digest}\n" for kind, digest in self.entries()), encoding="utf-8")
        os.replace(partial, self._path)

    def _blocks_host(self, host: str | None) -> bool:
        return bool(host) and any(("domain", _hash(parent)) in self._entries for parent in _parents(host))

    def blocks_email(self, email: str) -> bool:
        if not self._entries:
            return False
        email = email.strip().lower()
        return ("email", _hash(email)) in self._entries or self._blocks_host(email_domain(email))

    def blocks_site(self, url: str | None) -> bool:
        url = clean_url(url)
        if not url or not self._entries:
            return False
        try:
            host = urlsplit(url).hostname
        except ValueError:
            return False
        return self._blocks_host(host)
