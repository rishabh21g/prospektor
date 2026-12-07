---
title: Queues and workers
description: The task queues, which service consumes each, how tasks are claimed, retried and repaired, the concurrency and fairness settings, and the scheduler's jobs.
---

The queues are Taskiq on Redis Streams. Postgres is the truth and a message is a hint that carries ids
only: every search task is a row in `search_tasks` before its message is sent, and a worker acts only
after it claims that row. A lost message, a crashed worker or a flushed Redis delays work; it never
loses it, because the scheduler re-sends whatever Postgres says is still owed.

## Queues

Each queue is the stream `pk:queue:<name>` read by the consumer group `pk-workers`
(`prospektor/tasks/queues.py`). A delayed message (a retry, a deferred task) waits in the sorted set
`pk:queue:<name>:delayed`; every worker moves due messages onto the stream once a second.

| Queue | Task names | Consumed by | Redelivery after | Stream length cap |
| --- | --- | --- | --- | --- |
| `search` | `search.run` (plan), `search.stage` (discover, resolve, finalize), `lead.merge`, `search.cancel` | `worker-search` | 15 min | 10,000 |
| `crawl` | `crawl.lead`, `crawl.site` | `worker-crawl` | 5 min | 500,000 |
| `enrich` | `lead.enrich`, `lead.score`, `lead.opener`, `lead.website`, `ai.icp_from_site` | `worker-enrich` | 10 min | 500,000 |
| `sync` | `export.build`, `sync.plan`, `sync.run_batch`, `sync.webhook`, `sync.pull`, `source.purge` | `worker-enrich` | 10 min | 100,000 |
| `scheduled` | `scheduled.job` | `scheduler` | 2 h | 10,000 |

"Redelivery after" is how long a message read but not acknowledged stays with a dead consumer before
another one may take it. `queues.py` also defines a `browser` queue; no stage sends to it and no
service consumes it.

The role decides the queues (`deploy/docker/entrypoint.sh`):

```sh
worker-search  prospektor-worker --queues search --module prospektor.workers.search
worker-crawl   prospektor-worker --queues crawl  --module prospektor.workers.crawl
worker-enrich  prospektor-worker --queues enrich,sync \
                 --module prospektor.workers.enrich --module prospektor.workers.website \
                 --module prospektor.workers.exports --module prospektor.integrations.push \
                 --module prospektor.integrations.inbound --module prospektor.integrations.pull \
                 --module prospektor.workers.source_purge
scheduler      prospektor-scheduler
```

## Worker modules

| Module | Tasks | What it does |
| --- | --- | --- |
| `workers/search.py` | `search.run`, `search.stage`, `lead.merge`, `search.cancel` | Plan, resolve, merge and finalize; cancellation |
| `workers/discover.py` | `search.stage` for `discover:<source>:<page>` | One page of a live discovery source with the organisation's key |
| `workers/crawl.py` | `crawl.lead`, `crawl.site` | One site into `site_cache`; `crawl.site` serves single-company lookups from `/api/v2/enrich/company` |
| `workers/enrich.py` | `lead.enrich`, `lead.score`, `lead.opener` | The email waterfall, the ICP score and the opener |
| `workers/place_enrich.py` | (inside `lead.enrich`) | The organisation's own enrichers, under their per-search and monthly caps |
| `workers/website.py` | `lead.website` | Finds a missing website through the web-search provider |
| `workers/ai_jobs.py` | `ai.icp_from_site` | Reads an organisation's own site and builds an ICP; the job record lives in Redis |
| `workers/exports.py` | `export.build` | Writes an export file to the object store |
| `integrations/push.py` | `sync.plan`, `sync.run_batch` | Turns a selection into sync items, then sends them to the target in batches |
| `integrations/inbound.py`, `integrations/pull.py` | `sync.webhook`, `sync.pull` | Applies unsubscribes, deletions and merges a target reports |
| `workers/source_purge.py` | `source.purge` | Deletes what an organisation holds from one source |
| `workers/scheduler.py` | `scheduled.job` | Runs the scheduler's jobs |

The shared pieces: `workers/stage.py` claims, runs and completes a stage; `workers/graph.py` decides
which tasks follow a finished one; `workers/dispatch.py` maps stages to task names and sends;
`workers/runtime.py` holds the process's pools and clients; `workers/providers.py` and
`tasks/limits.py` keep calls inside each provider's limits.

## Claim, lease and retry

A search task row moves through `pending`, `queued`, `running`, then `succeeded`, `failed`,
`skipped` or `cancelled`.

1. A worker receives a message and claims its row with one conditional `UPDATE`: `queued` to
   `running`, `attempts + 1`, a lease owner and a lease expiry. A message whose row is not `queued`
   (already done, claimed by someone else, cancelled) is acknowledged and dropped.
2. The stage runs under its timeout. Long stages extend their lease every third of it.
3. On success, the completion and the rows of the next tasks commit in one transaction. Their
   messages are sent after the commit.
4. On an error, the row goes back to `queued` with a backoff of 1 s, 4 s, then 16 s (plus up to 25%
   jitter), sent as a delayed message. After 3 attempts it is `failed`. An error no retry can fix
   (an unknown region, an unknown category) fails at once.
5. A task that is waiting on a provider's rate limit is put back without using an attempt.

| Stage | Lease | Timeout |
| --- | --- | --- |
| `plan` | 120 s | 60 s |
| `discover` | 120 s | the connector's own |
| `resolve`, `finalize` | 300 s | 900 s |
| `crawl` | 120 s | 90 s |
| `merge` | 60 s | 30 s |
| `enrich` | 180 s | 150 s |
| `score`, `opener`, `website` | 120 s | 90 s |

The message is acknowledged once the handler returns, even when the stage failed: the retry comes
from Postgres, not from the stream. A message is redelivered by Redis only when its worker died
before acknowledging it.

A per-lead task that fails for good still creates what follows it, so the lead moves on: a failed
crawl gets its merge, a failed merge its enrich, a failed enrich its score. A discover source that
keeps failing is skipped and `resolve` runs. Only a failed `plan` or `resolve` fails the search.

## Idempotency

Delivery is at least once, so every task is safe to run twice:

- The claim decides. A second message for the same row finds it no longer `queued` and stops.
  Every later write presents the attempt number it claimed with, so a worker whose lease expired
  cannot overwrite a newer attempt.
- Stage writes repeat cleanly. Lead ids are derived from the search and the place key, inserts use
  `ON CONFLICT`, and `score` and `opener` skip a lead that already has a result.
- Credit movements carry a unique `dedupe_key`, so a repeated settlement charges nothing.
- Tasks outside `search_tasks` keep their state in their own rows: `exports` for `export.build`,
  `sync_runs` and `sync_items` for pushes, `org_sources.last_purge` for `source.purge`. A duplicate
  message finds the work taken or done.
- A message shape never changes in place; a new shape gets a new task name. A worker that does not
  know a task name leaves the message unacknowledged for a newer worker, so a rolling deploy loses
  nothing.

## Concurrency

Each worker process runs a bounded number of tasks per queue, and reads ahead exactly that many
messages so that nothing waits in one process while another is idle (`prospektor/tasks/worker.py`).

| Queue | Variable the process reads | Set in `compose.yml` from | Compose default | Code default |
| --- | --- | --- | --- | --- |
| `search` | `PROSPEKTOR_WORKER_CONCURRENCY` | `PROSPEKTOR_SEARCH_CONCURRENCY` | 4 | 16 |
| `crawl` | `PROSPEKTOR_CRAWL_CONCURRENCY` | `PROSPEKTOR_CRAWL_CONCURRENCY` | 6 | 20 |
| `enrich` | `PROSPEKTOR_WORKER_CONCURRENCY` | `PROSPEKTOR_ENRICH_CONCURRENCY` | 6 | 16 |
| `sync` | `PROSPEKTOR_SYNC_CONCURRENCY` | `PROSPEKTOR_SYNC_CONCURRENCY` | 2 | 4 |
| `scheduled` | `PROSPEKTOR_SCHEDULED_CONCURRENCY` | `PROSPEKTOR_SCHEDULED_CONCURRENCY` | 2 | 2 |

Inside `worker-search`, at most `PROSPEKTOR_SEARCH_HEAVY_CONCURRENCY` (default 2) `resolve` tasks run
at once per process, because each reads the lake with DuckDB in memory. Set the variables in `.env`;
see [configuration](../self-hosting/configuration.md) and [scaling](./scaling.md).

## Fairness between organisations

Per-lead tasks are born `pending`. A row becomes `queued`, and its message is sent, only while its
organisation has fewer tasks queued or running on that queue than the queue's window. One large
search therefore cannot fill a queue for everyone else. Each finished task tops its window up again,
and the scheduler's reconciler pumps any window that went idle.

| Window | Variable | Default |
| --- | --- | --- |
| Crawl tasks per organisation | `PROSPEKTOR_CRAWL_ORG_WINDOW` | 20 |
| The crawl window while fewer than 20 crawl tasks are queued across all organisations | `PROSPEKTOR_CRAWL_ORG_WINDOW_MAX` | 80 |
| Enrich tasks per organisation | `PROSPEKTOR_ENRICH_ORG_WINDOW` | 40 |
| Search-queue tasks (mostly merges) per organisation | `PROSPEKTOR_MERGE_ORG_WINDOW` | 100 |
| Searches running at once per organisation | the org setting `max_running_searches` | 3 |

A search over the running limit stays `queued` and starts when one of the organisation's searches
finishes. The window variables are read by the workers and the scheduler; `compose.yml` does not pass
them, so add them to the `environment` of `worker-search`, `worker-crawl`, `worker-enrich` and
`scheduler` to change them.

## Graceful shutdown

On `SIGTERM` a worker stops reading, gives running tasks `PROSPEKTOR_WORKER_GRACE_S` (default 30 s)
to finish, then cancels the rest. A cancelled task's lease is expired at once and its message stays
unacknowledged; the next `reconcile` run, at most 30 seconds later, re-queues it (the attempt
counts). Keep the grace below each service's
`stop_grace_period` in `compose.yml` (60 s for `worker-search`, `worker-enrich` and `scheduler`, 90 s
for `worker-crawl`), or Docker kills the process before it can release its tasks. A redeploy during a
running search therefore delays it and does not break it.

## The scheduler

`prospektor-scheduler` is one process with three parts: a clock that decides which jobs are due and
puts them on the `scheduled` queue, a consumer of that queue, and a heartbeat. Run exactly one. The
clock that holds the Redis lock `pk:sched:leader` (30 s expiry, renewed every 10 s) is the only one
that enqueues, so a second scheduler idles behind it. Each job run also takes its own lock, so one
job never runs twice at once, and every job is idempotent and bounded per run.

| Job | Every | What it does |
| --- | --- | --- |
| `reconcile` | 30 s (`PROSPEKTOR_RECONCILE_INTERVAL_S`) | Re-queues tasks whose lease expired (or fails them when their attempts are spent), re-sends `queued` rows nobody claimed for `PROSPEKTOR_ORPHAN_QUEUED_S` (120 s), pumps idle fairness windows, and creates `finalize` for searches with no open task |
| `reap` | 5 min | Winds down searches past their deadline (`PROSPEKTOR_SEARCH_MAX_MINUTES`, 120 after start) or with no progress for `PROSPEKTOR_SEARCH_STALL_MINUTES` (30). A stalled search has its open tasks re-sent twice, at least 4 minutes apart, then is wound down. A wound-down search keeps its leads and ends `partial` with `error_code` `deadline` or `stalled`. |
| `settle_unsettled` | 5 min | Settles credits of searches that ended more than 2 minutes ago without settlement |
| `resend_exports` | 5 min | Re-sends `export.build` for exports open over 10 minutes; fails those open over an hour |
| `check_ledger` | daily | Compares every organisation's credit totals with its ledger and logs any difference |
| `create_partitions` | daily | Creates this month's lead partitions and the next three |
| `expire_exports` | daily | Deletes export files older than 7 days |
| `suppression.purge` | daily, and on demand | Removes stored values covered by a suppression entry |
| `org.purge` | daily | Purges organisations deleted 30 days ago, 20 per run |
| `sync_pull` | 6 h | Opens the day's inbound pull for each connection that supports polling |
| `refresh_sources` | daily | Ingests the newest release of each source in `PROSPEKTOR_LAKE_SOURCES` for the countries in `PROSPEKTOR_LAKE_COUNTRIES` into the places lake. Runs up to 6 hours, stops when the lake's disk has less than `PROSPEKTOR_LAKE_MIN_FREE_GB` (10) free, and is not retried before the next day after a failure. |

`prospektor-scheduler --healthcheck` is the container's health check. It passes when this
container's heartbeat is fresh, some scheduler holds the leader lock, and `reconcile` succeeded
within the last 2 minutes.
