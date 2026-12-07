"""Monthly partitions of the lead tables, keyed on the time part of the lead id.

A partition must exist before its month's leads are written: rows that land in the DEFAULT
partition block the creation of the partition they belong to.
"""

import re
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import Connection, text

from prospektor.core.ids import time_prefix

PARTITIONED_TABLES = ("leads", "lead_contacts", "lead_sources")
MONTHS_AHEAD = 3
_PARTITION_NAME = re.compile(rf"^({'|'.join(PARTITIONED_TABLES)})_(default|\d{{4}}_\d{{2}})$")


class Month(NamedTuple):
    year: int
    month: int

    def next(self) -> "Month":
        return Month(self.year + 1, 1) if self.month == 12 else Month(self.year, self.month + 1)

    def start(self) -> datetime:
        return datetime(self.year, self.month, 1, tzinfo=UTC)


def month_of(when: datetime) -> Month:
    when = when.astimezone(UTC) if when.tzinfo else when
    return Month(when.year, when.month)


def months_from(first: Month, count: int) -> Iterator[Month]:
    month = first
    for _ in range(count):
        yield month
        month = month.next()


def bounds(month: Month) -> tuple[str, str]:
    """The lead-id range of a month: inclusive lower bound, exclusive upper bound."""
    return time_prefix("lead", month.start()), time_prefix("lead", month.next().start())


def partition_name(table: str, month: Month) -> str:
    return f"{table}_{month.year:04d}_{month.month:02d}"


def is_partition(table_name: str) -> bool:
    return _PARTITION_NAME.match(table_name) is not None


def partition_statements(month: Month) -> list[str]:
    lower, upper = bounds(month)
    return [
        f"CREATE TABLE IF NOT EXISTS {partition_name(table, month)} PARTITION OF {table} "
        f"FOR VALUES FROM ('{lower}') TO ('{upper}')"
        for table in PARTITIONED_TABLES
    ]


def ensure_partitions(connection: Connection, months: Iterable[Month]) -> None:
    """Create the three tables' partitions for each month. Safe to repeat."""
    for month in months:
        for statement in partition_statements(month):
            connection.execute(text(statement))


def ensure_upcoming_partitions(connection: Connection, now: datetime | None = None) -> None:
    """This month and the next three, which is how far ahead the scheduler keeps them."""
    first = month_of(now or datetime.now(UTC))
    ensure_partitions(connection, months_from(first, MONTHS_AHEAD + 1))
