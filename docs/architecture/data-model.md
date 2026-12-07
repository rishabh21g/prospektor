---
title: Data model
description: The Postgres tables, the id format, how row-level security separates organisations, the four database roles, and how the credit ledger works.
---

Postgres 16 is the only durable store of the server. Every table is created by the Alembic migrations
in `prospektor/db/migrations/versions/`; the SQLAlchemy models in `prospektor/db/models/` mirror
them. `prospektor-admin db upgrade` applies the migrations.

## Tables

**Accounts**

| Table | Holds |
| --- | --- |
| `orgs` | The tenant: name, settings (such as `max_running_searches`), the running credit totals `credit_balance` and `credit_reserved`, and `deleted_at` for a soft delete. |
| `users` | People who sign in with an email address and a password. |
| `memberships` | A user's role in an organisation: `owner`, `admin` or `member`. |
| `sessions` | Signed-in browsers, referenced by the `__Host-pk_session` cookie. |
| `auth_tokens` | Single-use tokens: email verification, password reset, invitation. |
| `api_keys` | `pk_live_` keys stored as a SHA-256 hash, with their scopes (`read`, `write`, `enrich`). |
| `audit_log` | Who did what and when: sign-ups, new organisations, revoked keys, purges and similar actions. Insert-only for the application. |

**Searches and leads**

| Table | Holds |
| --- | --- |
| `searches` | One row per search: parameters, status and stage, region and categories as resolved, counts, the credit reservation and settlement, deadlines. |
| `search_tasks` | The durable state of every stage of every search, keyed by `(search_id, lead_id, stage)`. See [queues and workers](./queues-and-workers.md). |
| `search_events` | The search's event log, numbered by `seq`, which the event stream replays. |
| `search_source_calls` | Requests one search has made to one source paid with the organisation's own key, held against that source's per-search cap. |
| `leads` | One business in one search's results, with its `place_key`, fields, its `category` and `category_ids` (that category and every broader one, for the category filter), flags (`has_email`, `has_verified_email`), score and opener. |
| `lead_contacts` | One row per email, phone, website or social value of a lead, with its provenance (see [pipeline](./pipeline.md#provenance)). |
| `lead_sources` | One row per source record a lead was built from, with the entity-resolution match. |
| `lists`, `list_leads` | Saved sets of leads from any number of searches. |
| `share_links` | A secret address to one search's or one list's results. |
| `exports` | Export files being built or ready, and when they expire. |
| `idempotency_keys` | The stored response of a request sent with an `Idempotency-Key` header. |

**Credits and usage**

| Table | Holds |
| --- | --- |
| `credit_ledger` | Every credit movement, one row each. The record of truth for balances. |
| `usage_counters` | Daily per-organisation counts for the usage page. Not the billing record. |

**Suppression, sources and integrations**

| Table | Holds |
| --- | --- |
| `suppression_entries` | Emails and domains that must never appear in results, stored as SHA-256 hashes. A row with no `org_id` is global and applies to everyone. |
| `org_sources` | Which sources an organisation has enabled, their settings and acknowledgements, and the state of its latest purge of each. Holds no credential. |
| `connections` | An organisation's connected accounts and own keys, for live sources and for push targets. Credentials are sealed with `PROSPEKTOR_CREDENTIALS_KEYS`. |
| `sync_runs`, `sync_items` | One push or pull, and the outcome of each lead in it. |
| `sync_links` | The lasting link between a lead and its record in the target, so a second push updates it. |
| `field_mappings` | Which lead field goes into which field of a target. |

**Shared caches** (no `org_id`; they hold only what was fetched with the platform's keys)

| Table | Holds | Kept for |
| --- | --- | --- |
| `site_cache` | Crawl results per URL: status, fetch tier, emails, phones, a text excerpt | 30 days; 7 days for `robots` and `blocked` |
| `verification_cache` | Verifier answers per address, keyed by the address's SHA-256 hash | 30 days |
| `email_finder_cache` | Platform finders' answers per domain | 30 days |
| `geocode_cache` | Region lookups | 180 days |
| `source_snapshots` | The places-lake catalogue: one row per ingested release of a bulk source and its status | until retired |

An expired cache row is ignored on read and replaced by the next fetch.

## Ids

An id is a short prefix, an underscore and a ULID, for example `srch_01JB8Q5K3Z…`
(`prospektor/core/ids.py`). A ULID starts with its creation time, so ids sort by age.

| Prefix | Used for |
| --- | --- |
| `org` | organisations |
| `usr` | users |
| `sess` | sessions |
| `tok` | auth tokens and suppression-removal tokens |
| `key` | API keys |
| `srch` | searches |
| `lead` | leads |
| `list` | lists |
| `exp` | exports |
| `shr` | share links |
| `conn` | connections |
| `sync` | sync runs |
| `purge` | purges of one source's data |
| `icp` | ICP-from-website jobs |

A lead id is derived from its search id and its `place_key`, with the search's creation time as its
time part, so running `resolve` again produces the same ids and inserts nothing twice. A `place_key`
is a hash of the anchor source record and identifies the same business across searches.

## Partitions

`leads`, `lead_contacts` and `lead_sources` are partitioned by month on the lead id, whose first ten
characters are its time (`prospektor/db/partitions.py`). Partitions are named like `leads_2026_12`.
The scheduler's daily `create_partitions` job and `db upgrade` create this month's partition and the
next three. Each table also has a `_default` partition that should stay empty; the job logs an error
when it is not. The API refuses a new search with `503 unavailable` while this month's partition is
missing.

## Organisations and row-level security

Every tenant table has an `org_id` column and one policy:

```sql
org_id = current_setting('app.org_id', true)
```

A transaction sees nothing until it names its organisation. `set_org(session, org_id)`
(`prospektor/db/engine.py`) runs `set_config('app.org_id', …, true)`, scoped to the transaction, and
`org_sessions(...)` does the same at the start of every transaction it opens. The policies are
`FORCE`d, so they apply to a table's owner too.

| Table group | Policy |
| --- | --- |
| `searches`, `search_events`, `leads`, `lead_contacts`, `lead_sources`, `lists`, `list_leads`, `exports`, `idempotency_keys`, `org_sources`, `credit_ledger`, `usage_counters`, `connections`, `sync_runs`, `sync_items`, `sync_links`, `field_mappings`, `share_links`, `search_source_calls` | Own organisation only |
| `search_tasks` | Own organisation for `prospektor_api` and `prospektor_worker`; rows on the `crawl` and `browser` queues for `prospektor_crawl` |
| `suppression_entries` | Read own and global rows; insert and delete own rows only. A global entry is added only through the `add_global_suppression` function. |
| Account tables, shared caches | No row policy; access is by grants |

## Database roles

Each service logs in as its own role through its own `PROSPEKTOR_DATABASE_URL`
(`prospektor/db/roles.py`).

| Role | Services | Row-level security | May |
| --- | --- | --- | --- |
| `prospektor_api` | `api` | Enforced | Read and write the account tables and the tenant tables; insert into the ledger, the audit log and events; read the shared caches. No DDL. |
| `prospektor_worker` | `worker-search`, `worker-enrich` | Enforced | Read and write the tenant tables; read and update `orgs`; write the verification, finder and geocode caches; insert into the ledger, the audit log and events. |
| `prospektor_crawl` | `worker-crawl` | Enforced | Read and update its own `search_tasks` rows and write `site_cache`. It reads no lead, contact or account table. It creates the `merge` that follows a crawl through the `add_crawl_successor` function. |
| `prospektor_admin` | `scheduler`, `migrate`, `prospektor-admin` | Bypassed (`BYPASSRLS`) | Owns the schema: migrations, partitions, sweeps across organisations, purges. |

The ledger, the audit log and `search_events` are insert-only for `prospektor_api` and
`prospektor_worker`: neither role has `UPDATE` or `DELETE` on them.

`prospektor-admin db bootstrap` creates the four login roles and the admin role's grants
(`prospektor/db/bootstrap.py`). It reads the passwords from `PROSPEKTOR_DB_API_PASSWORD`,
`PROSPEKTOR_DB_WORKER_PASSWORD`, `PROSPEKTOR_DB_CRAWL_PASSWORD` and `PROSPEKTOR_DB_ADMIN_PASSWORD`,
connects with `--admin-url`, else `PROSPEKTOR_DB_BOOTSTRAP_URL`, else `PROSPEKTOR_DATABASE_URL`, and
changes only what is missing, so it is safe on every deploy. `--reset-passwords` sets the passwords
again. The `migrate` service runs it before `db upgrade`. Where the only login is a superuser (a
development database, the tests), `PROSPEKTOR_DATABASE_ROLE` names the role to take at connection
start.

## Credits

Credits are the unit an organisation spends (`prospektor/core/credits/`). Each cost is a whole number
of credits per unit, default 1, set by a `PROSPEKTOR_CREDITS_PER_*` variable; a self-hosted instance
can set them to 0.

| Metric | Variable | Charged for |
| --- | --- | --- |
| `lead` | `PROSPEKTOR_CREDITS_PER_LEAD` | each stored lead |
| `scored_lead` | `PROSPEKTOR_CREDITS_PER_SCORED_LEAD` | each lead a model scored |
| `verified_email` | `PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL` | each distinct address that got a verification answer, from the verifier or the cache (an `unknown` or a failed lookup is free) |
| `found_email` | `PROSPEKTOR_CREDITS_PER_FOUND_EMAIL` | each distinct address a platform finder found |
| `enrich` | `PROSPEKTOR_CREDITS_PER_ENRICH` | a single-company lookup (`/api/v2/enrich/company`), once per domain per UTC day |
| `draft` | `PROSPEKTOR_CREDITS_PER_DRAFT` | one email the platform's model wrote (`POST /api/v2/leads/{id}/draft`); a template draft is free |

A search moves credits in four steps:

1. **Reserve** at submit. The unit is the per-lead cost plus the scoring, verification and finding
   costs the search asked for. The reservation is `unit × limit`, or the `budget`, whichever is
   smaller; with neither, the whole balance. A balance below one unit is refused with
   `402 insufficient_credits`.
2. **Trim** after `resolve`: the reservation drops to what the stored leads can cost, and the rest
   goes back to the balance.
3. **Claim** before each paid step: the step takes its units from the reservation, or is skipped
   when the reservation is used up. A search can do less than asked, never cost more than reserved.
4. **Settle** at `finalize`: the reservation is released and each metric is charged from the stored
   results (lead rows, score results, addresses checked and found), capped at the reservation. A
   search cancelled with its results discarded is not charged for leads. The scheduler's
   `settle_unsettled` job settles any search whose `finalize` died first.

Charges for `enrich` and `draft` are taken directly from the balance in the request, with no
reservation.

The ledger rules:

- `credit_ledger` is append-only. Each row has a signed `delta` and a `kind`: `grant`, `reserve`,
  `release`, `settle`, `charge`, `refund` or `adjust`.
- The balance is the sum of the ledger. `orgs.credit_balance` and `orgs.credit_reserved` are running
  totals, updated in the same transaction as the ledger rows under a lock on the `orgs` row, and a
  `CHECK` keeps the balance from going negative.
- A unique `(org_id, dedupe_key)` makes every movement happen once: `reserve:<search>`,
  `settle:<search>:<metric>`, `signup:<user>`, `draft:<request>`.
- The scheduler's daily `check_ledger` job recomputes every organisation's totals from the ledger
  and logs any difference. It corrects nothing.
- Calls made with an organisation's own provider keys are counted, not charged.

## Retention and purges

| What | When it goes |
| --- | --- |
| Export files | Deleted 7 days after they are built (scheduler, `expire_exports`, daily). |
| A deleted organisation | Soft-deleted at once (keys revoked, open searches cancelled); its rows and export files are purged 30 days later (scheduler, `org.purge`, daily). Its `credit_ledger` and `audit_log` rows are kept, with the org id only. |
| Values covered by a suppression entry | Removed from leads, contacts and the shared caches when a removal request is confirmed, and daily for every global entry (`suppression.purge`). |
| One source's data in one organisation | Deleted on request by `source.purge` on the `sync` queue: every value and lead that exists only through that source. |
| Cache rows | Ignored after their expiry and replaced on the next fetch. |
| A cancelled search | Its leads are deleted unless it was cancelled with its results kept. |
