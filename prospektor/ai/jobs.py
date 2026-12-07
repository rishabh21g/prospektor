"""The "ICP from website" job record: written by the API, filled by `worker-enrich`, read back by the API.

It lives in Redis for a day under the org's id; nothing about it is kept in Postgres.
"""

from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel

from prospektor.ai.site_profile import IcpBuild, IcpProfile

JOB_KEY = "pk:ai:icp:{org_id}:{job_id}"
JOB_TTL_MS = 24 * 3600 * 1000

JobStatus = Literal["queued", "running", "done", "failed"]
# Why a job failed: robots.txt refused, the site blocked the crawler, it did not load, or the model key was refused.
JobError = Literal["robots", "blocked", "error", "model_refused"]


class Store(Protocol):
    async def get(self, key: str) -> str | None: ...

    async def put(self, key: str, value: str, ttl_ms: int) -> None: ...


class IcpJob(BaseModel):
    id: str
    org_id: str
    url: str
    status: JobStatus = "queued"
    created_at: datetime
    finished_at: datetime | None = None
    profile: IcpProfile | None = None
    icp: str | None = None  # the profile as the ideal-customer text a search takes
    pages_read: int = 0
    generated_by: Literal["model", "heuristic"] | None = None
    error: JobError | None = None

    def finished(self, build: IcpBuild) -> "IcpJob":
        return self.model_copy(update={
            "status": "done", "finished_at": datetime.now(UTC), "profile": build.profile,
            "icp": build.profile.icp_text(), "pages_read": build.pages_read, "generated_by": build.generated_by,
        })  # fmt: skip

    def failed(self, error: JobError) -> "IcpJob":
        return self.model_copy(update={"status": "failed", "finished_at": datetime.now(UTC), "error": error})


def job_key(org_id: str, job_id: str) -> str:
    return JOB_KEY.format(org_id=org_id, job_id=job_id)


async def save(store: Store, job: IcpJob) -> None:
    await store.put(job_key(job.org_id, job.id), job.model_dump_json(), JOB_TTL_MS)


async def load(store: Store, org_id: str, job_id: str) -> IcpJob | None:
    """The org's job, or None: another org's job id reads as unknown."""
    raw = await store.get(job_key(org_id, job_id))
    return None if raw is None else IcpJob.model_validate_json(raw)
