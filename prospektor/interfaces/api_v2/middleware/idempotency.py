"""`Idempotency-Key` on the routes whose policy says `idempotent`.

The row is taken `in_progress` before the handler runs. The response is held until it is stored, so
a client that has its answer can always replay it. A `5xx` is not stored: the retry runs again.
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse, Response

from prospektor.interfaces.api_v2.errors import (
    ApiError,
    request_id_of,
    validation_failed,
)
from prospektor.interfaces.api_v2.middleware.asgi import (
    App,
    Message,
    Receive,
    Scope,
    Send,
    headers_of,
    is_http,
    resources_of,
    send_error,
    state_of,
)
from prospektor.interfaces.api_v2.policy import resolve
from prospektor.storage.idempotency import IdempotencyStore

logger = logging.getLogger(__name__)

HEADER = "Idempotency-Key"
REPLAYED = "Idempotent-Replayed"
_KEY = re.compile(r"^[\x21-\x7e]{1,128}$")


def request_hash(body: bytes) -> bytes:
    """SHA-256 of the canonical body: key order and spacing of a JSON body do not matter."""
    try:
        canonical = json.dumps(json.loads(body), sort_keys=True, separators=(",", ":")).encode()
    except ValueError:
        canonical = body
    return hashlib.sha256(canonical).digest()


@dataclass
class IdempotencyTicket:
    """On `request.state.idempotency` while an idempotent request runs.

    A handler whose response must commit with its own writes (the search submit, with its credit
    reservation) calls `complete` inside its transaction; otherwise the middleware stores the response.
    """

    store: IdempotencyStore
    org_id: str
    route: str
    key: str
    completed: bool = False

    async def complete(self, session: AsyncSession, code: int, body: Any) -> None:
        await self.store.finish(self.org_id, self.route, self.key, code, body, session=session)
        self.completed = True


async def _read_body(receive: Receive) -> bytes:
    chunks = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise ConnectionError("The client went away before the body arrived.")
        chunks.append(message.get("body", b""))
        if not message.get("more_body"):
            return b"".join(chunks)


def _replaying(body: bytes, receive: Receive) -> Receive:
    """Hand the body already read to the handler, then defer to the real channel (disconnects)."""
    delivered = False

    async def replay() -> Message:
        nonlocal delivered
        if delivered:
            return await receive()
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replay


def _stored_body(messages: list[Message]) -> Any:
    raw = b"".join(message.get("body", b"") for message in messages if message["type"] == "http.response.body")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


class IdempotencyMiddleware:
    def __init__(self, app: App):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not is_http(scope) or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return
        route = resolve(scope)
        key = headers_of(scope).get(HEADER)
        principal = state_of(scope).get("principal")
        # Ignored where it is not honoured, and where there is no organisation to scope it to.
        if key is None or not route.policy.idempotent or principal is None or not principal.org_id:
            await self.app(scope, receive, send)
            return
        if not _KEY.fullmatch(key):
            error = validation_failed({HEADER: "must be 1 to 128 printable ASCII characters"})
            await send_error(scope, receive, send, error)
            return
        store = resources_of(scope).idempotency
        org_id = principal.org_id
        body = await _read_body(receive)
        begun = await store.begin(org_id, route.name, key, request_hash(body))
        if begun.outcome != "started":
            await self._answer(scope, receive, send, begun.outcome, begun.response_code, begun.response_body)
            return
        ticket = IdempotencyTicket(store, org_id, route.name, key)
        state_of(scope)["idempotency"] = ticket
        held: list[Message] = []

        async def hold(message: Message) -> None:
            held.append(message)

        try:
            await self.app(scope, _replaying(body, receive), hold)
            status = next(m["status"] for m in held if m["type"] == "http.response.start")
            if status >= 500:
                if not ticket.completed:
                    await store.abandon(org_id, route.name, key)
            elif not ticket.completed:
                await store.finish(org_id, route.name, key, status, _stored_body(held))
        except BaseException:
            # Covers a crash, a cancelled request and a failed store write alike.
            if not ticket.completed:
                await _abandon_quietly(store, org_id, route.name, key)
            raise
        for message in held:
            await send(message)

    async def _answer(self, scope: Scope, receive: Receive, send: Send, outcome: str, code: int | None, body: Any) -> None:
        if outcome == "mismatch":
            error = ApiError(
                422, "idempotency_key_reuse", "This Idempotency-Key was already used with a different request body."
            )
            await send_error(scope, receive, send, error)
        elif outcome == "in_progress":
            error = ApiError(
                409, "idempotency_in_progress", "The first request with this Idempotency-Key is still running."
            )
            await send_error(scope, receive, send, error)
        else:
            response: Response = (
                Response(status_code=code or 200) if body is None else JSONResponse(body, status_code=code or 200)
            )
            response.headers[REPLAYED] = "true"
            logger.info("Idempotent replay %s", request_id_of(scope))
            state_of(scope)["idempotent_replay"] = True
            await response(scope, receive, send)


async def _abandon_quietly(store: IdempotencyStore, org_id: str, route: str, key: str) -> None:
    try:
        await store.abandon(org_id, route, key)
    except Exception:
        logger.warning("An idempotency row was left in progress; it expires in 5 minutes", exc_info=True)
