---
title: Configuration
description: Every environment variable Prospektor reads, its default, which services read it and what it does.
---

Prospektor is configured with environment variables only. With Docker Compose they live in `.env`
(start from [`.env.example`](https://github.com/rishabh21g/prospektor/blob/main/.env.example)); with one service per container, each service's list is
in `deploy/services/<service>.env.example`.

Every variable is read when a container starts, so a change needs a restart of the services that read
it (`docker compose up -d` recreates the ones whose configuration changed). The exceptions are the web
image's build arguments `NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_HOSTED_URL` and
`PROSPEKTOR_API_INTERNAL_URL`: they are compiled into the web image, so changing them needs a rebuild.

Conventions on this page:

- **Default** is what you get with `compose.yml` and the published images when the variable is unset or
  empty. "required" means `docker compose` or the service refuses to start without it.
- **Used by** names the services that read the variable. "python" means every Python service: `api`,
  `worker-search`, `worker-crawl`, `worker-enrich`, `scheduler` and `migrate`.
- Provider keys are read as `PROSPEKTOR_<NAME>` first, with the provider's own unprefixed name as a
  fallback: `PROSPEKTOR_HUNTER_API_KEY` or `HUNTER_API_KEY`. The prefixed one wins when both are set.
  `compose.yml` passes on only the prefixed names (plus `MILLIONVERIFIER_API_KEY`); the fallback is
  mostly useful for the CLI and the MCP server.

## Core

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_VERSION` | `latest` | compose | Image tag for all three images, for example `0.2.0`. Pin it in production. |
| `PROSPEKTOR_ROLE` | set per service | Python image | Which service the container runs: `api`, `worker-search`, `worker-crawl`, `worker-enrich`, `scheduler` or `migrate`. |
| `PROSPEKTOR_ENV` | `prod` | python | `prod` or `dev`. `dev` allows a plain-HTTP session cookie and the `log` email mode. |
| `PROSPEKTOR_LOG_LEVEL` | `INFO` | python | Log level of the Python services. |
| `PROSPEKTOR_PUBLIC_ORIGIN` | required | api, worker-enrich | The site's origin as the browser sees it: `https://leads.example.com`, no path, no trailing slash. Browser writes from any other origin are refused. Links in exports and pushed CRM records point here. `prospektor-admin` also uses it for the links it prints. |

## Secrets

Generate them as shown; see [Security](./security.md) for storing and rotating them.

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_SECRET_KEY` | required | api | Signs sessions, CSRF tokens and download links. At least 32 random bytes, base64: `openssl rand -base64 32`. |
| `PROSPEKTOR_CREDENTIALS_KEYS` | required | api, worker-search, worker-enrich | Key ring that encrypts the provider keys and CRM tokens organisations store. Comma-separated `<id>:<base64 of 32 bytes>`; the first key encrypts, every key decrypts. `echo "k1:$(openssl rand -base64 32)"`. |

## Database and Redis

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_POSTGRES_PASSWORD` | required | postgres, migrate, backup | Password of the Postgres superuser `prospektor`. `openssl rand -hex 24`. |
| `PROSPEKTOR_DB_API_PASSWORD` | required | migrate, api | Password of the `prospektor_api` login. |
| `PROSPEKTOR_DB_WORKER_PASSWORD` | required | migrate, worker-search, worker-enrich | Password of the `prospektor_worker` login. |
| `PROSPEKTOR_DB_CRAWL_PASSWORD` | required | migrate, worker-crawl | Password of the `prospektor_crawl` login. |
| `PROSPEKTOR_DB_ADMIN_PASSWORD` | required | migrate, scheduler | Password of the `prospektor_admin` login, which owns the schema. |
| `PROSPEKTOR_REDIS_PASSWORD` | required | redis, python | Redis password. |
| `PROSPEKTOR_DATABASE_URL` | built by compose | python | The service's own login, `postgresql+psycopg://<role>:<password>@<host>:5432/prospektor`. Set it yourself when each service runs on its own. |
| `PROSPEKTOR_REDIS_URL` | built by compose | python | `redis://:<password>@<host>:6379/0`. |
| `PROSPEKTOR_DB_BOOTSTRAP_URL` | superuser URL, built by compose | migrate | A superuser login for `prospektor-admin db bootstrap`, which creates the roles. Falls back to `PROSPEKTOR_DATABASE_URL`. |
| `PROSPEKTOR_DB_POOL_SIZE` | `10` | api | Database connections kept per API process. |
| `PROSPEKTOR_DB_MAX_OVERFLOW` | `10` | api | Extra connections an API process may open under load. |
| `PROSPEKTOR_DB_STATEMENT_TIMEOUT_MS` | `5000` | api | Postgres cancels an API statement after this long; the request gets a 503. `0`: no limit. |
| `PROSPEKTOR_POSTGRES_SHARED_BUFFERS` | `192MB` | postgres | Postgres `shared_buffers`. |
| `PROSPEKTOR_REDIS_MAXMEMORY` | `192mb` | redis | Redis memory cap. The policy is `noeviction`: a full Redis refuses writes rather than drop queued tasks. |

The passwords go inside URLs, so use letters and digits only. To change one later, set the new value and
run `prospektor-admin db bootstrap --reset-passwords` (the `migrate` service with that command).

## API and accounts

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_API_HOST` | `0.0.0.0` in the image | api | Address the API listens on. |
| `PROSPEKTOR_API_PORT` | `8220` | api | Port the API listens on. |
| `PROSPEKTOR_API_WORKERS` | `1` | api | Uvicorn processes in the container. |
| `PROSPEKTOR_TRUSTED_PROXIES` | `10.0.0.0/8,172.16.0.0/12,192.168.0.0/16` | api | Networks whose `X-Forwarded-For` the API believes: your proxy and the web container. Used for rate limits and audit logs. |
| `PROSPEKTOR_CORS_ORIGINS` | empty | api | Other origins allowed to call the API from a browser, comma-separated. Empty: same origin only. |
| `PROSPEKTOR_SIGNUP_MODE` | `open` | api | `open`, `invite_only` (only with an invitation link) or `closed` (no new accounts). |
| `PROSPEKTOR_SIGNUP_CREDITS` | `500` | api | Credits a new organisation starts with. |
| `PROSPEKTOR_EMAIL_MODE` | `off` | api | `off`: no email is sent; resets and invitations are links printed by `prospektor-admin user reset-link` and `org invite`. `log` writes each link to the API log; refused when `PROSPEKTOR_ENV=prod`. |
| `PROSPEKTOR_PLATFORM_ADMINS` | empty | api | Account emails allowed into the dashboard's Admin section and `/api/v2/admin`, comma-separated. Only verified addresses count. |
| `PROSPEKTOR_PLATFORM_ADMIN_MAX_GRANT` | `100000` | api | Most credits one admin grant may add. |
| `PROSPEKTOR_FEATURES` | empty | api | Search options offered, comma-separated: `scoring`, `verification`, `email_finding`. Each needs its provider keys on `worker-enrich`. (`browser_crawl` is accepted but the published image has no browser tier; leave it out.) |
| `PROSPEKTOR_PHOTON_URL` | Photon's public server | api | Place suggestions while a region is typed. Set your own Photon server for heavy use. |
| `PROSPEKTOR_RL_ENABLED` | `true` | api | Turns the API's rate limits off when `false`. |
| `PROSPEKTOR_RL_<CLASS>_<SCOPE>` | see below | api | Overrides one rate limit. |
| `PROSPEKTOR_JSON_BODY_MAX_BYTES` | `1048576` | api | Largest JSON request body. |
| `PROSPEKTOR_UPLOAD_BODY_MAX_BYTES` | `10485760` | api | Largest file upload (suppression lists). |
| `PROSPEKTOR_REQUEST_TIMEOUT_SECONDS` | `30` | api | Time limit of one request. |
| `PROSPEKTOR_ENRICH_SYNC_SECONDS` | `20` | api | How long a single-company enrich request waits for the crawl before it answers without the result. |
| `PROSPEKTOR_EXPORT_SYNC_ROWS` | `10000` | api | Largest search downloaded directly as CSV; a bigger one goes through an export file. |
| `PROSPEKTOR_BULK_SELECTION_MAX` | `10000` | api | Most leads one bulk action may select. |
| `PROSPEKTOR_SSE_MAX_STREAMS` | `500` | api | Open live search streams per API process. |

### Rate limits

Each limit is a token bucket written `rate_per_minute/burst`, for example `PROSPEKTOR_RL_SEARCH_SUBMIT_ORG=20/10`.
A request is counted against every scope that applies: the API key, the user and the organisation, or
the client address when nobody is signed in. A malformed value stops the API at start.

| Class | `KEY` | `USER` | `ORG` | `IP` |
|---|---|---|---|---|
| `READ` | 300/100 | 600/200 | 1500/500 | |
| `SUGGEST` | 300/100 | 300/100 | 1500/500 | |
| `WRITE` | 60/30 | 120/60 | 300/100 | |
| `SEARCH_SUBMIT` | 10/5 | 10/5 | 20/10 | |
| `ESTIMATE` | 30/10 | 30/10 | 60/20 | |
| `BULK` | 20/10 | 20/10 | 60/20 | |
| `EXPORT` | 6/3 | 6/3 | 12/6 | |
| `PUSH` | 6/3 | 6/3 | 12/6 | |
| `ENRICH` | 600/100 | 60/20 | 1200/200 | |
| `AI` | 30/10 | 30/10 | 120/40 | |
| `AUTH` | | | | 60/30 |
| `PUBLIC` | | | | 0.0834/5 (5 an hour) |
| `WEBHOOK` | | | | 600/200 |
| `SHARE` | 60/30 | 60/30 | | 60/30 |
| `UNAUTHENTICATED` | | | | 60/30 |

## Sessions and passwords

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_SESSION_COOKIE_NAME` | `__Host-pk_session` | api, web | Session cookie name. Must be the same on both. `pk_session` only for plain-HTTP development. |
| `PROSPEKTOR_COOKIE_SECURE` | `true` | api | `false` only with `PROSPEKTOR_ENV=dev`, for plain HTTP; the cookie is then `pk_session`. |
| `PROSPEKTOR_SESSION_IDLE_DAYS` | `14` | api | A session unused this long ends. |
| `PROSPEKTOR_SESSION_ABSOLUTE_DAYS` | `30` | api | A session ends this long after sign-in, used or not. |
| `PROSPEKTOR_SESSION_ROTATE_HOURS` | `24` | api | How often a session's id is replaced. |
| `PROSPEKTOR_SESSION_ROTATE_GRACE_SECONDS` | `60` | api | How long the replaced id still works, for requests in flight. |
| `PROSPEKTOR_REAUTH_MINUTES` | `15` | api | Sensitive account changes ask for the current password once the session is older than this. |
| `PROSPEKTOR_INVITE_DAYS` | `7` | api | How long an invitation link stays valid. |
| `PROSPEKTOR_ARGON2_MEMORY_KIB` | `19456` | api | Argon2id memory per password hash (19 MiB). |
| `PROSPEKTOR_ARGON2_TIME_COST` | `2` | api | Argon2id iterations. |
| `PROSPEKTOR_ARGON2_PARALLELISM` | `1` | api | Argon2id lanes. |
| `PROSPEKTOR_ARGON2_CONCURRENCY` | `4` | api | Password hashes computed at once per process. |
| `PROSPEKTOR_ARGON2_WAIT_SECONDS` | `5` | api | How long a password check waits for a free hashing slot before the request is refused as busy. |

## Search quotas

Per organisation.

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_MAX_RUNNING_SEARCHES` | `3` | api | Searches running at once. More wait as `queued`. |
| `PROSPEKTOR_MAX_QUEUED_SEARCHES` | `20` | api | Searches waiting at once; more are refused. |
| `PROSPEKTOR_SEARCHES_PER_DAY` | `500` | api | Searches submitted per day. |
| `PROSPEKTOR_SEARCH_STALL_MINUTES` | `30` | scheduler | A search with no progress this long has its open tasks sent again; on the third stall it is stopped. |
| `PROSPEKTOR_SEARCH_MAX_MINUTES` | `120` | worker-search, scheduler | Longest a search may run; past it, the search is stopped and keeps the leads found so far. |

## Credits

Every cost is a whole number of credits, `0` or more; empty keeps `1`. A self-hosted instance that does
not charge sets them all to `0`. A search keeps the costs in force when it was submitted.

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_CREDITS_PER_LEAD` | `1` | python | Per lead a search returns. |
| `PROSPEKTOR_CREDITS_PER_SCORED_LEAD` | `1` | python | Per lead scored. |
| `PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL` | `1` | python | Per address verified. |
| `PROSPEKTOR_CREDITS_PER_FOUND_EMAIL` | `1` | python | Per address found by an email finder. |
| `PROSPEKTOR_CREDITS_PER_ENRICH` | `1` | python | Per company enriched on its own (`POST /api/v2/enrich/company`). |
| `PROSPEKTOR_CREDITS_PER_DRAFT` | `1` | python | Per email drafted by the platform's model. |
| `PROSPEKTOR_CREDITS_PAID_CALLS` | `{}` | python | A JSON map of credits per call to a paid connector on the deployment's key, such as `{"google_places": 1}`. It is reported in the costs `GET /api/v2/me` returns; searches do not charge it. |

## Workers and concurrency

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_SEARCH_CONCURRENCY` | `4` | worker-search | Tasks in flight on the `search` queue (passed on as `PROSPEKTOR_WORKER_CONCURRENCY`). |
| `PROSPEKTOR_CRAWL_CONCURRENCY` | `16` | worker-crawl | Sites crawled at once. |
| `PROSPEKTOR_ENRICH_CONCURRENCY` | `8` | worker-enrich | Tasks in flight on the `enrich` queue (passed on as `PROSPEKTOR_WORKER_CONCURRENCY`). |
| `PROSPEKTOR_SYNC_CONCURRENCY` | `2` | worker-enrich | Tasks in flight on the `sync` queue: exports and CRM pushes. |
| `PROSPEKTOR_SCHEDULED_CONCURRENCY` | `2` | scheduler | Scheduled jobs run at once. |
| `PROSPEKTOR_WORKER_CONCURRENCY` | `16` | worker-search, worker-enrich | The per-process setting the two variables above map to, when a service runs on its own. |
| `PROSPEKTOR_WORKER_GRACE_S` | `30` | workers, scheduler | Seconds running tasks get after SIGTERM. Keep it below every stop grace period (30 s or more). |
| `PROSPEKTOR_SEARCH_HEAVY_CONCURRENCY` | `2` | worker-search | Entity-resolution steps, the memory-heavy part of a search, run at once per process. |
| `PROSPEKTOR_CRAWL_DELAY_MS` | `1000` | worker-crawl | Pause between two requests to one site. |
| `PROSPEKTOR_CRAWL_TIMEOUT_S` | `10` | worker-crawl | Timeout of one page fetch. |
| `PROSPEKTOR_OWN_ADDRESSES` | empty | worker-crawl, worker-enrich | This deployment's own public IP addresses, comma-separated: crawls and webhook pushes refuse to connect to them. |
| `PROSPEKTOR_MX_CONCURRENCY` | `50` | worker-enrich | MX lookups at once. |
| `PROSPEKTOR_CRAWL_ORG_WINDOW` | `20` | workers, scheduler | Crawl tasks one organisation may have queued at once. |
| `PROSPEKTOR_CRAWL_ORG_WINDOW_MAX` | `80` | workers, scheduler | How far that window widens when the crawl queue is quiet. |
| `PROSPEKTOR_ENRICH_ORG_WINDOW` | `40` | workers, scheduler | Enrich tasks one organisation may have queued at once. |
| `PROSPEKTOR_MERGE_ORG_WINDOW` | `100` | workers, scheduler | Search-queue tasks one organisation may have queued at once. |
| `PROSPEKTOR_ORPHAN_QUEUED_S` | `120` | scheduler | A queued task nobody has claimed for this long is sent again (its message was probably lost). |
| `PROSPEKTOR_RECONCILE_INTERVAL_S` | `30` | scheduler | How often the reconciler runs. |
| `PROSPEKTOR_ER_<NAME>` | see code | worker-search | Entity-resolution thresholds, for tuning: `NEAR_KM` (0.25), `FAR_KM` (2.0), `NAME_SIMILARITY` (90), `ADDRESS_NAME_SIMILARITY` (80), `MAX_CLUSTER_SPAN_KM` (0.5), `MAX_BLOCK` (200), `SHARED_HOST_MIN_LEADS` (5), `SHARED_HOST_NAME_SIMILARITY` (50). |

The defaults fit a 2 vCPU / 4 GB machine. On a bigger one, raise the concurrency and the memory limits
together; [Scaling](../architecture/scaling.md#sizing) has a table per machine size.

## Places lake

The scheduler can ingest whole bulk datasets into a local lake that searches read alongside Overture.
Off by default.

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_LAKE_SOURCES` | empty | scheduler | Bulk sources to ingest, comma-separated: `alltheplaces`, `foursquare_os`. Empty: none; searches read Overture alone. |
| `PROSPEKTOR_LAKE_COUNTRIES` | empty | scheduler | Two-letter country codes to ingest, comma-separated. |
| `PROSPEKTOR_LAKE_MIN_FREE_GB` | `10` | scheduler | An ingest stops, to retry the next day, with less than this free on the lake's disk. |
| `PROSPEKTOR_LAKE_CACHE_DIR` | `/cache/lake` | worker-search, scheduler, api | Where the lake and the Overture region extracts live. All three mount the same volume; `api` reads it to count the businesses of an estimate. |
| `PROSPEKTOR_FOURSQUARE_OS_TOKEN` | empty | scheduler | For `foursquare_os`: a Hugging Face read token of an account that accepted the dataset's terms. |
| `PROSPEKTOR_OVERTURE_RELEASE` | the newest | worker-search, api | Pins an Overture release by its name in Overture's catalog. Unset: the newest, checked once a day. |
| `PROSPEKTOR_DUCKDB_MEMORY_LIMIT` | `384MB` (extracts), `768MB` (lake queries) | worker-search, scheduler | DuckDB's memory cap. |

An AllThePlaces build is a 2.6 GB download: set `PROSPEKTOR_SCHEDULER_MEMORY=1024M` before you add it.

## Discovery sources

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_GOOGLE_PLACES_API_KEY` | empty | api, worker-search | The deployment's Google Places key. `GOOGLE_PLACES_API_KEY` and `GOOGLE_MAPS_API_KEY` are accepted too. |
| `PROSPEKTOR_SOURCES_DISABLED` | `foursquare_api,prospeo` | python | Connectors and integrations no organisation may use, comma-separated. Setting it replaces the default list. Add `webhook` or `clay` to turn those push targets off. |

An organisation's own Google Places key (Settings → Data sources in the dashboard) always wins. Every
organisation without one uses the deployment's key, and you pay Google for those calls. The only caps
are each organisation's search quotas. See [Discovery sources](../providers/discovery-sources.md).

## Email finders and verifiers

All read by `worker-enrich`. See [Email finders](../providers/email-finders.md),
[Verifiers](../providers/verifiers.md) and [the waterfall](../providers/waterfall.md).

| Variable | Default | Meaning |
|---|---|---|
| `PROSPEKTOR_EMAIL_FINDERS` | `auto` | `auto`: every finder with a key, cheapest first. Otherwise a comma-separated list that picks the finders and their order. |
| `PROSPEKTOR_ANYMAILFINDER_API_KEY` | empty | Anymailfinder key. |
| `PROSPEKTOR_ICYPEAS_API_KEY` | empty | Icypeas key. |
| `PROSPEKTOR_FINDYMAIL_API_KEY` | empty | Findymail key. |
| `PROSPEKTOR_HUNTER_API_KEY` | empty | Hunter key. |
| `PROSPEKTOR_PROSPEO_API_KEY` | empty | Prospeo key. Prospeo is on the default `PROSPEKTOR_SOURCES_DISABLED` list. |
| `PROSPEKTOR_EMAIL_VERIFIERS` | `auto` | `auto`: every verifier with a key, cheapest first. Otherwise a comma-separated list. |
| `PROSPEKTOR_MILLIONVERIFIER_API_KEY` | empty | MillionVerifier key (`MILLIONVERIFIER_API_KEY` also passed by compose). |
| `PROSPEKTOR_ZEROBOUNCE_API_KEY` | empty | ZeroBounce key. |
| `PROSPEKTOR_NEVERBOUNCE_API_KEY` | empty | NeverBounce key. |
| `PROSPEKTOR_FIND_CONCURRENCY` | `5` | Finder calls at once. |
| `PROSPEKTOR_FIND_RATE_PER_S` | `5` | Finder calls per second. |
| `PROSPEKTOR_VERIFY_CONCURRENCY` | `10` | Verifier calls at once. |
| `PROSPEKTOR_VERIFY_RATE_PER_S` | `50` | Verifier calls per second. |

## Website search

A lead with no website is looked up on a search API, and a site that can be tied to it is crawled. Off
unless the switch and a key are set. Set the same values on `worker-search` (which decides whether a
search creates website tasks) and `worker-enrich` (which makes the calls).

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_WEBSITE_SEARCH` | off | worker-search, worker-enrich | `1` turns the stage on. |
| `PROSPEKTOR_SERPER_API_KEY` | empty | worker-search, worker-enrich | Serper key. |
| `PROSPEKTOR_BRAVE_API_KEY` | empty | worker-search, worker-enrich | Brave Search key. Ignored unless `PROSPEKTOR_BRAVE_STORAGE_RIGHTS=1`. |
| `PROSPEKTOR_BRAVE_STORAGE_RIGHTS` | off | worker-search, worker-enrich | `1` only when your Brave plan grants the right to store results. |
| `PROSPEKTOR_WEBSITE_SEARCH_MAX_PER_SEARCH` | `100` | worker-search | Most leads of one search that are looked up. |
| `PROSPEKTOR_WEBSITE_SEARCH_RATE_PER_S` | `5` | worker-enrich | Lookups per second. |
| `PROSPEKTOR_WEBSITE_SEARCH_CONCURRENCY` | `4` | worker-enrich | Lookups at once. |

## AI

Scoring, outreach openers, email drafts and the ICP-from-a-website job. See [AI](../ai/index.md).

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_AI_PROVIDER` | `auto` | api, worker-enrich | `auto`, `anthropic`, `openai` or `none`. `auto` picks Anthropic when its key is set, else the OpenAI-compatible provider when an OpenAI key or `PROSPEKTOR_AI_BASE_URL` is set, else no model: scores are rule-based and drafts come from templates. |
| `PROSPEKTOR_AI_MODEL` | `claude-haiku-4-5` (Anthropic), `gpt-4o-mini` (OpenAI) | api, worker-enrich | Model name. Set it for any other OpenAI-compatible server. |
| `PROSPEKTOR_AI_BASE_URL` | empty | api, worker-enrich | An OpenAI-compatible endpoint: a gateway, OpenRouter, or a local Ollama or LM Studio server (no key needed). |
| `PROSPEKTOR_ANTHROPIC_API_KEY` | empty | api, worker-enrich | Anthropic key (`ANTHROPIC_API_KEY` accepted). |
| `PROSPEKTOR_OPENAI_API_KEY` | empty | api, worker-enrich | OpenAI or compatible key (`OPENAI_API_KEY` accepted). |
| `PROSPEKTOR_AI_EFFORT` | empty | api, worker-enrich | Anthropic output effort for models that take it: `low`, `medium`, `high`. |
| `PROSPEKTOR_AI_PRICES` | built-in prices for known models | api, worker-enrich | USD per million input and output tokens for the cost estimate, as JSON: `{"gpt-4o-mini": [0.15, 0.6]}`. |
| `PROSPEKTOR_AI_MAX_TOKENS` | `600` | worker-enrich | Output token cap per model call. |
| `PROSPEKTOR_AI_CONCURRENCY` | `8` | worker-enrich | Model calls at once. |
| `PROSPEKTOR_AI_RATE_PER_S` | `20` | worker-enrich | Model calls per second. |
| `PROSPEKTOR_CREDITS_PER_DRAFT` | `1` | api | Credits per drafted email. |
| `PROSPEKTOR_RL_AI_KEY` / `_USER` / `_ORG` | `30/10`, `30/10`, `120/40` | api | Rate limits on the AI endpoints. |

## Integrations

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_HUBSPOT_CLIENT_ID` | empty | api, worker-enrich | HubSpot OAuth app. Unset: HubSpot is not offered. |
| `PROSPEKTOR_HUBSPOT_CLIENT_SECRET` | empty | api, worker-enrich | HubSpot OAuth app secret. |
| `PROSPEKTOR_APOLLO_CLIENT_ID` | empty | api, worker-enrich | Apollo OAuth app. Unset: Apollo is not offered. |
| `PROSPEKTOR_APOLLO_CLIENT_SECRET` | empty | api, worker-enrich | Apollo OAuth app secret. |
| `PROSPEKTOR_APOLLO_AUTH_MODES` | `oauth` | api, worker-enrich | `oauth`, or `oauth,api_key` to also let a customer paste an Apollo API key. |
| `PROSPEKTOR_APOLLO_SCOPES` | Apollo's defaults | api, worker-enrich | Scopes your Apollo app was approved for, space- or comma-separated. |
| `PROSPEKTOR_SYNC_RATE_HEADROOM` | `0.8` | worker-enrich | Share of a vendor's request limit a push may use. |

The OAuth redirect URL to register with the vendor is
`<PROSPEKTOR_PUBLIC_ORIGIN>/api/v2/integrations/<hubspot|apollo>/oauth/callback`. HubSpot's webhook URL is
`<PROSPEKTOR_PUBLIC_ORIGIN>/api/v2/webhooks/hubspot`. See [Integrations](../integrations/index.md).

## Backups

Read by `backup`. See [Upgrades and backups](./upgrades-and-backups.md#backups).

| Variable | Default | Meaning |
|---|---|---|
| `PROSPEKTOR_BACKUP_SCHEDULE` | `02:00` | When the nightly dump runs, UTC. |
| `PROSPEKTOR_BACKUP_KEEP_DAYS` | `14` | Days of dumps kept on the `backups` volume. |
| `PROSPEKTOR_BACKUP_HEARTBEAT_URL` | empty | A dead-man URL fetched after each successful dump. |
| `PROSPEKTOR_BACKUP_S3_ENDPOINT_URL` | empty | S3-compatible endpoint for the off-site copy. |
| `PROSPEKTOR_BACKUP_S3_BUCKET` | empty | Bucket. Setting it turns the off-site copy on. |
| `PROSPEKTOR_BACKUP_S3_REGION` | `auto` | Region. |
| `PROSPEKTOR_BACKUP_S3_ACCESS_KEY_ID` | empty | Access key. |
| `PROSPEKTOR_BACKUP_S3_SECRET_ACCESS_KEY` | empty | Secret key. |
| `PROSPEKTOR_BACKUP_ENCRYPTION_KEY` | empty | Encrypts each dump before upload: `openssl rand -base64 32`. Without it nothing is uploaded. |
| `PROSPEKTOR_BACKUP_DRILL_DB` | `prospektor_drill` | Scratch database the drill restores into. |
| `PGHOST`, `PGUSER`, `PGDATABASE`, `PGPASSWORD` | set by compose | The superuser login, as libpq variables. |

## Web

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_WEB_BIND` | `127.0.0.1` | compose | Address the web container's port is published on. `0.0.0.0` exposes it directly. |
| `PROSPEKTOR_WEB_PORT` | `3220` | compose | Host port for the web container. |
| `PROSPEKTOR_API_INTERNAL_URL` | `http://api:8220` | web (build and run) | Where the web container reaches the API. Compiled in as the `/api` forward; read at run time by server-rendered pages. |
| `NEXT_PUBLIC_SITE_URL` | `PROSPEKTOR_PUBLIC_ORIGIN` on a local build; empty in the published image | web (build) | The canonical site URL in page metadata. |
| `NEXT_PUBLIC_HOSTED_URL` | empty | web (build) | A hosted instance the landing page links to. |
| `PROSPEKTOR_SESSION_COOKIE_NAME` | `__Host-pk_session` | web, api | Must match the API's cookie. |
| `PROSPEKTOR_MAP_TILES_URL` | OpenFreeMap | web | A map tile source to use instead. |
| `PROSPEKTOR_SUPPORT_EMAIL` | empty | web | Contact address shown in the UI. |

## Export files

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_OBJECT_STORE_DIR` | `/data/objects` | api, worker-enrich, scheduler | Directory for export files: `worker-enrich` writes them, `api` serves them through short-lived signed links, `scheduler` expires them. All three must mount the same volume. |

## Memory limits

Container memory limits in `compose.yml`. The defaults add up to about 4 GB.

| Variable | Default |
|---|---|
| `PROSPEKTOR_API_MEMORY` | `512M` |
| `PROSPEKTOR_WEB_MEMORY` | `384M` |
| `PROSPEKTOR_WORKER_SEARCH_MEMORY` | `768M` |
| `PROSPEKTOR_WORKER_CRAWL_MEMORY` | `384M` |
| `PROSPEKTOR_WORKER_ENRICH_MEMORY` | `320M` |
| `PROSPEKTOR_SCHEDULER_MEMORY` | `320M` |
| `PROSPEKTOR_MIGRATE_MEMORY` | `256M` |
| `PROSPEKTOR_POSTGRES_MEMORY` | `768M` |
| `PROSPEKTOR_REDIS_MEMORY` | `256M` |
| `PROSPEKTOR_BACKUP_MEMORY` | `128M` |

## Development, the CLI and the MCP server

| Variable | Default | Used by | Meaning |
|---|---|---|---|
| `PROSPEKTOR_HOME` | `~/.prospektor` | CLI, MCP server | Local data: caches, Overture extracts, the suppression list. |
| `PROSPEKTOR_DATABASE_ROLE` | empty | code on the host | With a superuser `PROSPEKTOR_DATABASE_URL`, the role to act as: `prospektor_api`, `prospektor_worker`, `prospektor_crawl` or `prospektor_admin`. |
| `PROSPEKTOR_API_MOCK` | off | web (`bun run dev`) | `1` serves the dashboard from built-in fixtures, with no API. |
| `PROSPEKTOR_TEST_DATABASE_URL` | empty | tests | Postgres for the tests that need one; they skip without it. |
| `PROSPEKTOR_TEST_REDIS_URL` | empty | tests | Redis for the tests that need one. |

The CLI and the MCP server also read the provider keys and AI variables above. See
[Development](../contributing/development.md) for running the code on your machine.
