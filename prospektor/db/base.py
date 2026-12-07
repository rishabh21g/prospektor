"""Declarative base and the column types the v2 schema uses.

The models carry what Alembic compares: columns, keys, foreign keys and indexes. `CHECK`
constraints live only in the migrations, which are the authority for the schema.
"""

from datetime import datetime
from typing import Annotated

from sqlalchemy import TIMESTAMP, Double, Text, text
from sqlalchemy.orm import DeclarativeBase, mapped_column

NOW = text("now()")
EMPTY_OBJECT = text("'{}'")
EMPTY_LIST = text("'[]'")
FALSE = text("false")
ZERO = text("0")

# `lead_` ids sort by time only under byte order, which the monthly partitions rely on.
LeadIdText = Text(collation="C")

CreatedAt = Annotated[datetime, mapped_column(server_default=NOW)]


class Base(DeclarativeBase):
    type_annotation_map = {
        str: Text,
        datetime: TIMESTAMP(timezone=True),
        float: Double,
    }
