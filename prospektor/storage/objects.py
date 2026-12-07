"""Object storage for export files: a small protocol and a local-directory store.

The provider is not chosen yet, so there is no S3 client here. `LocalObjectStore` keeps objects under
one directory shared by `api`, `worker-enrich` and `scheduler`, and its links are served by the API
itself (`GET /api/v2/objects/{key}`), signed and short-lived as a bucket's would be.

An S3-compatible store has to provide the same six calls: a streamed multipart `put` that replaces
the object only when complete, `exists` (HEAD), a streamed `open`, `delete`, `delete_prefix` (list and
batch-delete), and `signed_url` as a presigned GET (SigV4, `response-content-disposition` set to the
file name), which the bucket itself then serves and checks.
"""

import asyncio
import base64
import hashlib
import hmac
import os
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Callable
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from urllib.parse import quote, urlencode

from pydantic_settings import BaseSettings, SettingsConfigDict

SIGNED_URL_SECONDS = 5 * 60
OBJECTS_PATH = "/api/v2/objects"
_CHUNK_BYTES = 64 * 1024
_KEY_RE = re.compile(r"[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*")
_SIGNATURE_BYTES = 32


class ObjectNotFoundError(LookupError):
    pass


class LinkRefused(Exception):
    """A signed link that is not ours, was changed, or names another object."""


class LinkExpired(Exception):
    pass


class ObjectStore(Protocol):
    async def put(self, key: str, chunks: AsyncIterator[bytes]) -> int:
        """Write the object, replacing any earlier one only once every chunk is stored. Returns its size."""
        ...

    async def exists(self, key: str) -> bool: ...

    def open(self, key: str) -> AsyncIterator[bytes]:
        """The object's bytes in chunks. Raises `ObjectNotFoundError` on the first read."""
        ...

    async def delete(self, key: str) -> None:
        """Remove the object. Removing one that is not there is not an error."""
        ...

    async def delete_prefix(self, prefix: str) -> None:
        """Remove every object under `prefix/`."""
        ...

    def signed_url(self, key: str, *, filename: str, expires_in: int = SIGNED_URL_SECONDS) -> str | None:
        """A link anyone holding it may fetch until it expires. None when the store has no public endpoint."""
        ...


def checked_key(key: str) -> str:
    """Keys are built by us from ids; anything else (`..`, an absolute path) is refused."""
    if not _KEY_RE.fullmatch(key) or ".." in key.split("/"):
        raise ValueError(f"Not an object key: {key!r}")
    return key


class LinkSigner:
    """HMAC over the key, the file name and the expiry: a link cannot be moved to another object or extended."""

    def __init__(self, secret: bytes, now: Callable[[], float] = time.time):
        self._secret = secret
        self._now = now

    def _signature(self, key: str, filename: str, expires: int) -> str:
        message = f"object:{len(key)}:{key}:{len(filename)}:{filename}:{expires}".encode()
        digest = hmac.new(self._secret, message, hashlib.sha256).digest()[:_SIGNATURE_BYTES]
        return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    def query(self, key: str, filename: str, expires_in: int) -> dict[str, str]:
        expires = int(self._now()) + expires_in
        return {"expires": str(expires), "filename": filename, "signature": self._signature(key, filename, expires)}

    def verify(self, key: str, filename: str, expires: int, signature: str) -> None:
        expected = self._signature(key, filename, expires)
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            raise LinkRefused
        if expires <= self._now():
            raise LinkExpired


class LocalObjectStore:
    """Objects as files under `root`. Without a signer it has no public endpoint (workers, the scheduler)."""

    def __init__(self, root: Path, signer: LinkSigner | None = None):
        self._root = root
        self._signer = signer

    def _path(self, key: str) -> Path:
        return self._root / checked_key(key)

    async def put(self, key: str, chunks: AsyncIterator[bytes]) -> int:
        path = self._path(key)
        partial = path.with_name(f".{path.name}.{uuid.uuid4().hex}.part")
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        size = 0
        try:
            handle = await asyncio.to_thread(partial.open, "wb")
            try:
                async for chunk in chunks:
                    size += len(chunk)
                    await asyncio.to_thread(handle.write, chunk)
            finally:
                await asyncio.to_thread(handle.close)
            # One rename: a reader sees the old object or the new one, never half of either.
            await asyncio.to_thread(os.replace, partial, path)
        except BaseException:
            await asyncio.to_thread(partial.unlink, missing_ok=True)
            raise
        return size

    async def open(self, key: str) -> AsyncIterator[bytes]:
        path = self._path(key)
        try:
            handle = await asyncio.to_thread(path.open, "rb")
        except FileNotFoundError:
            raise ObjectNotFoundError(key) from None
        try:
            while chunk := await asyncio.to_thread(handle.read, _CHUNK_BYTES):
                yield chunk
        finally:
            await asyncio.to_thread(handle.close)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._path(key).is_file)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)

    async def delete_prefix(self, prefix: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._path(prefix.rstrip("/")), ignore_errors=True)

    def signed_url(self, key: str, *, filename: str, expires_in: int = SIGNED_URL_SECONDS) -> str | None:
        if self._signer is None:
            return None
        return f"{OBJECTS_PATH}/{quote(checked_key(key))}?{urlencode(self._signer.query(key, filename, expires_in))}"

    def verify(self, key: str, filename: str, expires: int, signature: str) -> None:
        """Raises `LinkRefused` or `LinkExpired`; the API calls it before serving a signed link."""
        if self._signer is None:
            raise LinkRefused
        self._signer.verify(checked_key(key), filename, expires, signature)


class ObjectStoreSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    # A directory every service that reads or writes export files mounts (compose: the `objects` volume).
    object_store_dir: Path = Path("/data/objects")


@lru_cache
def get_object_store() -> LocalObjectStore:
    """The process-wide store of a worker or the scheduler: it writes and deletes, and signs nothing."""
    return LocalObjectStore(ObjectStoreSettings().object_store_dir)


def org_exports_prefix(org_id: str) -> str:
    """Every export file of one org: what its purge removes."""
    return f"exports/{org_id}"


def export_prefix(org_id: str, export_id: str) -> str:
    return f"{org_exports_prefix(org_id)}/{export_id}"


def export_key(org_id: str, export_id: str, file_format: str) -> str:
    """`exports/<org_id>/<export_id>/leads.<format>`."""
    return f"{export_prefix(org_id, export_id)}/leads.{file_format}"
