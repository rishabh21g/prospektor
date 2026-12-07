"""Inbound provider webhooks. No session and no key: the signature is the caller.

The handler verifies, keeps each new event for 24 hours and queues `sync.webhook`; nothing else
happens in the request. It is mounted by the integrations router.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from prospektor.integrations import inbound, registry
from prospektor.integrations.provider import Provider, WebhookRejected
from prospektor.integrations.webhook_events import EventStore, MemoryEventStore, RedisEventStore
from prospektor.interfaces.api_v2.deps import get_resources, get_settings
from prospektor.interfaces.api_v2.errors import error_responses, not_found, unauthenticated
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.settings import ApiSettings

logger = logging.getLogger(__name__)
router = APIRouter()


def _providers(request: Request) -> dict[str, Provider]:
    """The same registry the integrations router reads from `app.state.providers`."""
    state = request.app.state
    if getattr(state, "providers", None) is None:
        state.providers = registry.providers()
    return state.providers


def webhook_events(request: Request) -> EventStore:
    state = request.app.state
    if getattr(state, "webhook_events", None) is None:
        redis = get_resources(request).redis
        state.webhook_events = RedisEventStore(redis) if redis is not None else MemoryEventStore()
    return state.webhook_events


@router.post(
    "/webhooks/{provider}",
    response_class=Response,
    responses={200: {"description": "Verified and queued"}, **error_responses("401 unauthenticated", "413 payload_too_large")},
)
@route_policy(rate_class="webhook")
async def receive_webhook(
    provider: str,
    request: Request,
    offered: Annotated[dict[str, Provider], Depends(_providers)],
    events: Annotated[EventStore, Depends(webhook_events)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    send: SendAfterCommit,
) -> Response:
    target = offered.get(provider)
    if target is None or not inbound.takes_webhooks(target):
        raise not_found()
    # The raw bytes, before any parsing: the signature is over exactly these. The 1 MB cap is the middleware's.
    body = await request.body()
    try:
        fresh = await inbound.accept(target, request.headers, body, f"{settings.origin}/api/v2/webhooks/{provider}", events, send)
    except WebhookRejected as refused:
        logger.warning("webhook of %s refused: %s", provider, refused)
        raise unauthenticated("The signature of this request does not hold.") from None
    logger.info("webhook of %s: %d new events", provider, fresh)
    return Response(status_code=200)
