"""What travels in a queue message: ids only, never lead data or secrets.

A message shape is never changed in place; a new shape gets a new task name.
"""

from pydantic import BaseModel, ConfigDict


class Message(BaseModel):
    """Base of every queue message. Other modules (`sync.*`) subclass it for their own ids."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    org_id: str


class TaskMessage(Message):
    """The key of a `search_tasks` row. The worker reads everything else from Postgres."""

    search_id: str
    lead_id: str = ""  # '' for search-level stages, as in `search_tasks`
    stage: str


class ExportMessage(Message):
    """`export.build`: its state is the `exports` row."""

    export_id: str


class SyncMessage(Message):
    """`sync.plan` and `sync.run_batch`: their state is the `sync_runs` row and its items."""

    run_id: str
    batch_no: int = 0


class SiteCrawlMessage(Message):
    """`crawl.site`: a crawl with no search behind it."""

    domain: str
    reason: str
    request_id: str


class IcpJobMessage(Message):
    """`ai.icp_from_site`: its state, the site's address included, is the job record in Redis (`prospektor.ai.jobs`)."""

    job_id: str
