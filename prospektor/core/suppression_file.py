"""A suppression import file read as a stream: bytes in, hashes out. Pure.

One value per line, or a CSV with a column named `email` or `domain`. Only the hash of each value is
kept, as in the table, so the uploaded addresses are held no longer than the line they came on.
"""

import csv
import hashlib
from dataclasses import dataclass, field

from prospektor.core.suppression import normalise

MAX_ROWS = 200_000
SAMPLE_SIZE = 20
_VALUE_COLUMNS = ("email", "domain")
_SHOWN_CHARS = 200


class TooManyRows(Exception):
    pass


class NotText(Exception):
    """The upload is not UTF-8 text."""


@dataclass(frozen=True)
class InvalidLine:
    line: int
    value: str
    error: str


def _cells(line: str) -> list[str]:
    try:
        return [cell.strip() for cell in next(csv.reader([line]), [])]
    except csv.Error:
        return [line.strip()]


@dataclass
class ValueFile:
    max_rows: int = MAX_ROWS
    # (kind, value_hash) -> the reason is the request's; the first line that named it is not kept.
    entries: set[tuple[str, bytes]] = field(default_factory=set)
    rows: int = 0
    invalid_count: int = 0
    invalid_sample: list[InvalidLine] = field(default_factory=list)
    _pending: bytes = b""
    _line: int = 0
    _columns: list[int] | None = None
    _started: bool = False

    def feed(self, data: bytes) -> None:
        if b"\x00" in data:
            raise NotText
        *lines, self._pending = (self._pending + data).split(b"\n")
        for line in lines:
            self._take(line)

    def close(self) -> None:
        if self._pending:
            self._take(self._pending)
            self._pending = b""

    def _take(self, raw: bytes) -> None:
        self._line += 1
        try:
            line = raw.decode("utf-8-sig" if self._line == 1 else "utf-8").strip()
        except UnicodeDecodeError:
            raise NotText from None
        if not line or line.startswith("#"):
            return
        cells = _cells(line)
        if not self._started:
            self._started = True
            named = [index for index, cell in enumerate(cells) if cell.lower() in _VALUE_COLUMNS]
            if named:
                self._columns = named
                return
        self.rows += 1
        if self.rows > self.max_rows:
            raise TooManyRows
        picked = [cells[index] for index in self._columns or [0] if index < len(cells)]
        for value in filter(None, picked):
            self._add(value)

    def _add(self, value: str) -> None:
        try:
            kind, normalised = normalise(value)
        except ValueError as error:
            self.invalid_count += 1
            if len(self.invalid_sample) < SAMPLE_SIZE:
                self.invalid_sample.append(InvalidLine(self._line, value[:_SHOWN_CHARS], str(error)))
            return
        self.entries.add((kind, hashlib.sha256(normalised.encode("utf-8")).digest()))
