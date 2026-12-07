"""`ai.icp_from_site` on the `enrich` queue: read the org's own website and turn it into an ideal-customer profile.

No task row: the job record in Redis is the state, and a lost message leaves it `queued` until it expires.
The site goes through the crawl's guarded fetcher and its robots rules; the model through its gate.
A refused key or an outage gives the rule-based profile rather than a failed job.
"""

import logging

from prospektor import tasks
from prospektor.ai import jobs
from prospektor.ai.accounting import record_step
from prospektor.ai.llm import LLMError, LLMRefused
from prospektor.ai.site_profile import IcpBuild, SiteText, SiteUnreadable, heuristic_profile, profile_from_text, read_site
from prospektor.crawl.robots import Robots
from prospektor.db import org_sessions
from prospektor.tasks import IcpJobMessage
from prospektor.workers import providers
from prospektor.workers.runtime import Runtime, get_runtime

logger = logging.getLogger(__name__)

TASK = "ai.icp_from_site"
MAX_TOKENS = 1500


def _heuristic(site: SiteText) -> IcpBuild:
    return IcpBuild(url=site.url, profile=heuristic_profile(site), pages_read=len(site.pages), generated_by="heuristic")


async def _profile(site: SiteText, runtime: Runtime) -> IcpBuild:
    steps = runtime.ai()
    breaker = providers.circuit(runtime)
    if steps is None or await breaker.reason(providers.MODEL):
        return _heuristic(site)
    watched = providers.WatchedModel(steps.client, providers.gate(runtime, providers.MODEL, "ai"), MAX_TOKENS)
    try:
        return await profile_from_text(site, watched)
    except LLMRefused as refused:
        await breaker.open(providers.MODEL, type(refused).__name__)
    except LLMError as error:
        logger.warning("the model could not read the site (%s); using the rule-based profile", error)
    return _heuristic(site)


async def _record(runtime: Runtime, org_id: str, build: IcpBuild, provider: str | None, model: str) -> None:
    async with org_sessions(runtime.sessions, org_id)() as session, session.begin():
        await record_step(session, org_id, "icp_from_site", provider, model, build.usage)


async def run_icp_job(message: IcpJobMessage, runtime: Runtime) -> jobs.IcpJob | None:
    """Fill the job record. Returns it, or None when it expired or was never written."""
    job = await jobs.load(runtime.keys, message.org_id, message.job_id)
    if job is None or job.status in ("done", "failed"):
        return job
    await jobs.save(runtime.keys, job.model_copy(update={"status": "running"}))
    fetcher = runtime.make_fetcher(runtime.gate.for_task())
    try:
        site = await read_site(job.url, fetcher, Robots(fetcher), delay=0)
    except SiteUnreadable as unread:
        finished = job.failed(unread.status)  # type: ignore[arg-type]
    else:
        build = await _profile(site, runtime)
        if build.usage.requests and (steps := runtime.ai()) is not None:
            await _record(runtime, message.org_id, build, steps.client.provider, steps.client.model)
        finished = job.finished(build)
    await jobs.save(runtime.keys, finished)
    return finished


@tasks.task(TASK, message_type=IcpJobMessage)
async def icp_from_site(message: IcpJobMessage) -> None:
    await run_icp_job(message, get_runtime())
