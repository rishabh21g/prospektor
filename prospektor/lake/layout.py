"""Where things are in the lake: `places/source=<name>/release=<id>/country=<CC>/`."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from prospektor.core.files import write_atomic
from prospektor.core.models import BBox
from prospektor.sources.base import ExtractStats

LAKE_ENV = "PROSPEKTOR_LAKE_URL"
MANIFEST = "_manifest.json"
RELEASE_INFO = "_release.json"

# These names go into paths and into SQL strings, so only the expected shapes are accepted.
_SOURCE_RE = re.compile(r"[a-z][a-z0-9_]{1,40}")
_RELEASE_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,60}")
_COUNTRY_RE = re.compile(r"[A-Z]{2}")


class FileEntry(BaseModel):
    name: str
    rows: int
    bytes: int
    sha256: str
    bbox: BBox | None  # None when no row in the file has coordinates
    zkey_min: int | None
    zkey_max: int | None


class Manifest(BaseModel):
    """What one country partition holds. Readers open only the files it lists."""

    schema_version: int
    source: str
    release: str
    country: str
    # False for a partition filled by bounding-box extracts (local mode): it holds only `extracts`.
    complete: bool
    extracts: list[BBox] = []
    rows: int
    files: list[FileEntry]
    stats: ExtractStats
    taxonomy_version: str

    @property
    def bytes(self) -> int:
        return sum(entry.bytes for entry in self.files)


class ReleaseInfo(BaseModel):
    """Written once a release has passed validation: the mark that every listed country is whole."""

    schema_version: int
    source: str
    release: str
    upstream: str
    taxonomy_version: str
    countries: dict[str, int]  # country -> rows
    rows: int
    bytes: int
    files: int
    stats: ExtractStats


def _checked(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.fullmatch(value):
        raise ValueError(f"unexpected {what}: {value!r}")
    return value


@dataclass(frozen=True)
class Lake:
    """A lake rooted at a local directory. Object storage is a later choice (build order, open decisions)."""

    root: Path

    @classmethod
    def from_env(cls) -> "Lake":
        url = os.environ.get(LAKE_ENV)
        if not url:
            raise RuntimeError(f"{LAKE_ENV} is not set")
        if "://" in url and not url.startswith("file://"):
            raise NotImplementedError(f"{LAKE_ENV}={url!r}: only a local directory is supported so far")
        return cls(Path(url.removeprefix("file://")))

    @classmethod
    def local(cls, home: Path) -> "Lake":
        """The CLI's own lake under $PROSPEKTOR_HOME."""
        return cls(home / "lake")

    def source_dir(self, source: str) -> Path:
        return self.root / "places" / f"source={_checked(_SOURCE_RE, source, 'source')}"

    def release_dir(self, source: str, release: str) -> Path:
        return self.source_dir(source) / f"release={_checked(_RELEASE_RE, release, 'release')}"

    def partition_dir(self, source: str, release: str, country: str) -> Path:
        return self.release_dir(source, release) / f"country={_checked(_COUNTRY_RE, country, 'country')}"

    def storage_prefix(self, source: str, release: str) -> str:
        """The `source_snapshots.storage_prefix` of a release."""
        return f"{self.release_dir(source, release).relative_to(self.root).as_posix()}/"

    def staging_dir(self, source: str, release: str) -> Path:
        _checked(_SOURCE_RE, source, "source"), _checked(_RELEASE_RE, release, "release")
        return self.root / "staging" / "ingest" / source / release

    def manifest(self, source: str, release: str, country: str) -> Manifest | None:
        path = self.partition_dir(source, release, country) / MANIFEST
        return Manifest.model_validate_json(path.read_text()) if path.exists() else None

    def countries(self, source: str, release: str) -> list[str]:
        """Countries with a manifest, complete or not."""
        found = self.release_dir(source, release).glob(f"country=*/{MANIFEST}")
        return sorted(path.parent.name.removeprefix("country=") for path in found)

    def release_info(self, source: str, release: str) -> ReleaseInfo | None:
        path = self.release_dir(source, release) / RELEASE_INFO
        return ReleaseInfo.model_validate_json(path.read_text()) if path.exists() else None

    def write_release_info(self, info: ReleaseInfo) -> None:
        write_atomic(self.release_dir(info.source, info.release) / RELEASE_INFO, info.model_dump_json(indent=2))

    def releases(self, source: str) -> list[str]:
        """Release directories on disk, whatever their state."""
        return sorted(path.name.removeprefix("release=") for path in self.source_dir(source).glob("release=*"))
