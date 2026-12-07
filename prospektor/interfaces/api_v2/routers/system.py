"""`/health`, `/ready`, `/meta`. No authentication, exempt from rate limits."""

import asyncio
import logging
from importlib import metadata
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from prospektor.interfaces.api_v2.deps import get_resources, get_settings
from prospektor.interfaces.api_v2.limits import EXEMPT
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.resources import (
    READY_TIMEOUT_S,
    ReadyCheck,
    Resources,
)
from prospektor.interfaces.api_v2.schemas.system import (
    Features,
    Health,
    Meta,
    MetaLimits,
    Readiness,
)
from prospektor.interfaces.api_v2.settings import ApiSettings

logger = logging.getLogger(__name__)
router = APIRouter(tags=["system"])


def version() -> str:
    try:
        return metadata.version("prospektor")
    except metadata.PackageNotFoundError:
        return "0.0.0"


@router.get("/health")
@route_policy(rate_class=EXEMPT)
async def health() -> Health:
    """Liveness: the process answers."""
    return Health()


async def _passes(name: str, check: ReadyCheck) -> bool:
    try:
        return bool(await asyncio.wait_for(check(), READY_TIMEOUT_S))
    except Exception:
        logger.warning("Readiness check %s failed", name, exc_info=True)
        return False


@router.get("/ready", response_model=Readiness, response_model_exclude_none=True, responses={503: {"model": Readiness}})
@route_policy(rate_class=EXEMPT)
async def ready(resources: Annotated[Resources, Depends(get_resources)]) -> JSONResponse:
    names = list(resources.ready_checks)
    # Each check opens its own connection, so they run side by side.
    results = await asyncio.gather(*(_passes(name, resources.ready_checks[name]) for name in names))
    checks = dict(zip(names, results, strict=True))
    if all(results):
        return JSONResponse({"status": "ok"})
    return JSONResponse({"status": "degraded", "checks": checks}, status_code=503)


@router.get("/meta")
@route_policy(rate_class=EXEMPT)
async def meta(settings: Annotated[ApiSettings, Depends(get_settings)]) -> Meta:
    """What this deployment can do, so a client can hide options the server cannot run."""
    enabled = set(settings.features)
    return Meta(
        version=version(),
        env=settings.env,
        signup_mode=settings.signup_mode,
        signup_credits=settings.signup_credits,
        email_mode=settings.email_mode,
        email_verification_required=settings.email_verification_required,
        features=Features(**{name: name in enabled for name in Features.model_fields}),
        limits=MetaLimits(export_sync_rows=settings.export_sync_rows, bulk_selection=settings.bulk_selection_max),
    )
