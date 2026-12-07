"""Cursor pagination: signed opaque cursors and small keyset helpers.

A cursor is `base64url(json(position)) . base64url(HMAC)`. The HMAC also covers the filters and the
sort the list was asked with, so a cursor moved to another query, or edited, is refused.
"""

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Generic, TypeVar

from fastapi import Query
from pydantic import BaseModel
from sqlalchemy import ColumnElement, tuple_

from prospektor.interfaces.api_v2.errors import ApiError, validation_failed

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
_MAX_CURSOR_CHARS = 2048
_SIGNATURE_BYTES = 16

Item = TypeVar("Item")
Row = TypeVar("Row")


class Page(BaseModel, Generic[Item]):
    data: list[Item]
    next_cursor: str | None = None
    # Present only when `include_total=true` was sent, on the endpoints marked (T).
    total: int | None = None


class PageParams(BaseModel):
    limit: int
    cursor: str | None
    include_total: bool


def page_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=_MAX_CURSOR_CHARS)] = None,
) -> PageParams:
    return PageParams(limit=limit, cursor=cursor, include_total=False)


def counted_page_params(
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=_MAX_CURSOR_CHARS)] = None,
    include_total: bool = False,
) -> PageParams:
    """For the endpoints marked (T): the only ones that take `include_total`."""
    return PageParams(limit=limit, cursor=cursor, include_total=include_total)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def binding_of(**query: Any) -> str:
    """The filters and sort a cursor belongs to, in one canonical string."""
    return json.dumps(query, sort_keys=True, separators=(",", ":"), default=str)


def _signature(secret: bytes, payload: str, binding: str) -> str:
    message = f"cursor:{len(binding)}:{binding}:{payload}".encode()
    return _b64(hmac.new(secret, message, hashlib.sha256).digest()[:_SIGNATURE_BYTES])


def encode_cursor(secret: bytes, position: Mapping[str, Any], binding: str = "") -> str:
    """`position` is the sort values and the id of the last row of the page."""
    payload = _b64(json.dumps(position, separators=(",", ":"), default=str).encode())
    return f"{payload}.{_signature(secret, payload, binding)}"


def invalid_cursor() -> ApiError:
    return validation_failed({"cursor": "is not valid for this list, its filters and its sort"})


def decode_cursor(secret: bytes, cursor: str, binding: str = "") -> dict[str, Any]:
    payload, separator, signature = cursor.partition(".")
    if not separator or not hmac.compare_digest(signature.encode(), _signature(secret, payload, binding).encode()):
        raise invalid_cursor()
    try:
        position = json.loads(_unb64(payload))
    except (ValueError, binascii.Error):
        raise invalid_cursor() from None
    if not isinstance(position, dict):
        raise invalid_cursor()
    return position


def cut(rows: Sequence[Row], limit: int) -> tuple[list[Row], bool]:
    """Query `limit + 1` rows; this returns the page and whether another follows."""
    return list(rows[:limit]), len(rows) > limit


def after(columns: Sequence[ColumnElement[Any]], values: Sequence[Any], descending: bool = False) -> ColumnElement[bool]:
    """Keyset condition for rows past the cursor; `columns` end with the id, all in one direction."""
    row, position = tuple_(*columns), tuple_(*values)
    return row < position if descending else row > position
