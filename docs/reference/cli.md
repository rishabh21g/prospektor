---
title: CLI reference
description: Every command and option of prospektor, prospektor-admin and the server entry points.
---

The package installs six commands. `prospektor` and `prospektor-mcp` run locally with no account and
no database. The other four run the hosted service and need the `server` extra.

| Command | What it is | Needs |
| --- | --- | --- |
| `prospektor` | Search and suppression on your machine | Base install |
| `prospektor-mcp` | The MCP server on stdio | Base install |
| `prospektor-admin` | Operator commands: organisations, users, keys, credits, searches, schema | `server` extra, Postgres |
| `prospektor-api-v2` | The HTTP API | `server` extra, Postgres, Redis |
| `prospektor-worker` | A queue worker | `server` extra, Postgres, Redis |
| `prospektor-scheduler` | The scheduler | `server` extra, Postgres, Redis |

Without the extra, a server command exits with the line to install it:
`pip install 'prospektor[server]'` (or `uv sync --extra server`). For a walkthrough of the local CLI,
see [the CLI guide](../getting-started/cli.md).

## prospektor

```text
prospektor [--version] COMMAND
```

| Option | Meaning |
| --- | --- |
| `--version` | Print the installed version and exit. |
| `--help` | Show help and exit. |

### prospektor search

Find businesses in a region and write them to a CSV or JSON file.

```text
prospektor search CATEGORY --region REGION [OPTIONS]
```

`CATEGORY` is a business type such as `dentist` or `dentists`. Separate several with commas:
`"dentist,orthodontist"`. It resolves to the same categories as on the hosted API
([how](../architecture/pipeline.md#plan)).

| Option | Default | Meaning |
| --- | --- | --- |
| `--region TEXT` | Required | A place name (`"Sydney NSW"`) or `lat,lng`. |
| `--radius TEXT` | None | Radius around the region's centre, e.g. `25km`. Required when `--region` is `lat,lng`. Without it, a place name uses the bounding box the geocoder returns. |
| `--out PATH` | `leads.csv` or `leads.json` | File to write. A `.json` name writes JSON. |
| `--format csv\|json` | From the `--out` extension, else `csv` | Output format. |
| `--limit N` | None | Keep only the top N leads by confidence. |
| `--crawl` / `--no-crawl` | `--crawl` | Crawl each business's website for emails and phones. |
| `--min-confidence FLOAT` | `0.6` | Drop Overture records below this confidence (0 to 1). |
| `--include-personal` | Off | Keep personal-looking emails (`jane.smith@`), dropped by default. |
| `--icp TEXT` | None | Your ideal customer in plain words. Scores each lead 0 to 100 with your AI provider, or with rules when none is set. |
| `--offer TEXT` | None | What you sell, used when drafting openers. |
| `--tone TEXT` | `friendly and professional` | Tone for the drafted openers. |
| `--icp-from URL` | None | Your own website: read it to fill in `--icp`, `--offer` and `--tone` when they are not given. |
| `--draft` | Off | Draft a first email for each lead scoring 60 or more. Adds `draft_subject` and `draft_body`, only for drafts that pass the checks. Needs `--icp` or `--icp-from`. |
| `--sender-name TEXT` | None | Your name, to sign drafted emails. |
| `--verify` | Off | Check every email with the verifiers whose keys are set (`MILLIONVERIFIER_API_KEY`, `ZEROBOUNCE_API_KEY`, `NEVERBOUNCE_API_KEY`). `PROSPEKTOR_EMAIL_VERIFIERS` picks and orders them. |
| `--find-emails` / `--no-find-emails` | `--find-emails` | Ask the email finders whose keys are set (`PROSPEKTOR_EMAIL_FINDERS`) about a business the crawl left without an address. Needs a verifier key too. |
| `--browser` | Off | Retry blocked sites in a headless browser. Slower; needs `uv sync --extra browser` and `playwright install chromium`. |
| `--only-verified` | Off | Keep only emails the verifier accepted. Implies `--verify`. |

Example:

```sh
prospektor search dentist --region "Leeds" --radius 10km --verify --out leads.csv
```

The command prints progress, then a summary: records found and kept after deduplication, the share
with a website, phone and email (before and after the crawl), verification counts per verifier,
emails found by finders, and AI scoring cost. The first run prints a one-time notice about outreach
law.

| Exit code | Meaning |
| --- | --- |
| `0` | The file was written. |
| `1` | An unknown category, a region that could not be found, a missing API key, an invalid value (such as a radius), or `--draft` without `--icp`. Nothing was written. |
| `2` | A usage error: a missing argument or an unknown option. |
| `130` | Interrupted with Ctrl-C. Nothing was written; crawled sites stay cached, so running the same command again resumes. |

### prospektor suppress

Manage the suppression list: emails and domains that never appear in output. Entries are stored as
SHA-256 hashes in `$PROSPEKTOR_HOME`.

| Command | Argument | Meaning |
| --- | --- | --- |
| `prospektor suppress add VALUE` | An email address, or a domain such as `example.com` | Never output this email, or anything on this domain. A domain removes every email on it (subdomains included) and any business whose website is on it. |
| `prospektor suppress remove VALUE` | The email or domain exactly as it was added | Take it off the list. |
| `prospektor suppress list` | None | Show how many emails and domains are suppressed, and their hashes. |

The original values cannot be shown. To check one, add it again: you are told if it was already
suppressed.

### Environment

The local CLI reads these variables. Provider keys take the `PROSPEKTOR_` prefix, and the unprefixed
name is accepted as a fallback (`PROSPEKTOR_HUNTER_API_KEY` or `HUNTER_API_KEY`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `PROSPEKTOR_HOME` | `~/.prospektor` | Caches, Overture extracts and the suppression list. |
| `PROSPEKTOR_EMAIL_FINDERS` | `auto` | Which finders to ask, in order. `auto`: every finder with a key, cheapest first. |
| `PROSPEKTOR_EMAIL_VERIFIERS` | `auto` | Which verifiers to ask, in order. |
| `PROSPEKTOR_<FINDER>_API_KEY` | None | `ANYMAILFINDER`, `ICYPEAS`, `FINDYMAIL`, `HUNTER`, `PROSPEO`. |
| `PROSPEKTOR_<VERIFIER>_API_KEY` | None | `MILLIONVERIFIER`, `ZEROBOUNCE`, `NEVERBOUNCE`. |
| `PROSPEKTOR_AI_PROVIDER` | Chosen from the keys set | `anthropic` or `openai` (any OpenAI-compatible server). |
| `PROSPEKTOR_ANTHROPIC_API_KEY`, `PROSPEKTOR_OPENAI_API_KEY` | None | AI provider keys for `--icp`, `--icp-from` and `--draft`. |
| `PROSPEKTOR_OVERTURE_RELEASE` | The latest release | Pin the Overture release to read. |

The full list, including the AI model settings, is in [configuration](../self-hosting/configuration.md).
How finders and verifiers are chained is in [the waterfall](../providers/waterfall.md).

## prospektor-mcp

```text
prospektor-mcp
```

Runs the MCP server on stdio. It takes no options; an MCP client starts it. It reads the same
environment variables as `prospektor`. Setup for Claude Code, Claude Desktop and Cursor is in
[the MCP guide](../getting-started/mcp.md).

## prospektor-admin

Operator commands. They read `PROSPEKTOR_DATABASE_URL` and work across organisations, so run them as
the `prospektor_admin` database login: in a deployment, inside the `scheduler` container
(`docker compose exec scheduler prospektor-admin org list`).

```text
prospektor-admin [--install-completion] [--show-completion] GROUP COMMAND [ARGS]
```

Wherever a command takes `ORG`, it accepts an organisation id (`org_...`) or name.

### org

| Command | Arguments and options | Meaning |
| --- | --- | --- |
| `org create NAME` | `NAME`: display name, need not be unique | Create an organisation with no members, keys or credits. Invite its owner next. |
| `org list` | None | List organisations with their credit balance and member count. |
| `org invite ORG EMAIL` | `--role owner\|admin\|member` (default `owner`) | Print a one-time invitation link. |

### user

| Command | Arguments | Meaning |
| --- | --- | --- |
| `user list` | None | List users (never a password hash). |
| `user disable EMAIL` | The user's email address | Block the user from signing in and end their sessions. Takes effect on the next request. |
| `user reset-link EMAIL` | The user's email address | Print a one-time password-reset link, valid for one hour. The reset path while no email is sent. |

### key

| Command | Arguments and options | Meaning |
| --- | --- | --- |
| `key create ORG` | `--label TEXT` (default empty): what the key is for. `--scopes TEXT` (default `read,write`): comma-separated `read`, `write`, `enrich`. | Create an API key. It is printed once and cannot be shown again. |
| `key list ORG` | None | List an organisation's API keys (never the keys themselves). |
| `key revoke KEY_ID` | `KEY_ID`: `key_...`, from `key list` | Revoke an API key. Takes effect on the next request. |

### credits

| Command | Arguments and options | Meaning |
| --- | --- | --- |
| `credits grant ORG AMOUNT` | `ORG` may also be a member's email address. `AMOUNT`: credits to add. `--reason TEXT` (default empty): recorded in the ledger. | Add credits to an organisation's ledger, so the workers can run its searches. |

### search

Searches run by the workers.

| Command | Meaning |
| --- | --- |
| `search submit CATEGORY --org ORG --region REGION [OPTIONS]` | Queue a search and print its id. |
| `search status SEARCH_ID` | Show a search's status and its tasks by stage and state. `SEARCH_ID` is `srch_...`. |
| `search cancel SEARCH_ID [--discard]` | Cancel a queued or running search. Leads found so far are kept unless `--discard` deletes them. |
| `search grant ORG AMOUNT [--reason TEXT]` | The same as `credits grant`. |

`search submit` options:

| Option | Default | Meaning |
| --- | --- | --- |
| `--org TEXT` | Required | Organisation id or name. |
| `--region TEXT` | Required | Place name (`"Sydney NSW"`) or `lat,lng`. |
| `--radius TEXT` | None | Radius around the region's centre, e.g. `25km`. |
| `--limit N` | None | Keep only the top N leads by confidence. |
| `--crawl` / `--no-crawl` | `--crawl` | Crawl each business's website for emails and phones. |
| `--min-confidence FLOAT` | `0.6` | Drop records below this confidence (0 to 1). |
| `--include-personal` | Off | Keep personal-looking emails. |
| `--icp TEXT` | None | Your ideal customer in plain words; scores each lead. |
| `--offer TEXT` | None | What you sell, used when drafting openers. |
| `--tone TEXT` | `friendly and professional` | Tone for the drafted openers. |
| `--verify` | Off | Check every email with the verifier. |
| `--only-verified` | Off | Keep only accepted emails. Implies `--verify`. |

### db

| Command | Arguments and options | Meaning |
| --- | --- | --- |
| `db bootstrap` | `--admin-url TEXT`: a superuser login (default `PROSPEKTOR_DB_BOOTSTRAP_URL`, then `PROSPEKTOR_DATABASE_URL`). `--reset-passwords`: set every role's password from `PROSPEKTOR_DB_*_PASSWORD` again. | Create the four login roles and the admin role's grants that are missing. Safe to repeat. |
| `db upgrade [REVISION]` | `REVISION` (default `head`). `--database-url TEXT` (default `PROSPEKTOR_DATABASE_URL`). | Migrate the schema forward and create the upcoming monthly lead partitions. |
| `db downgrade REVISION` | `--database-url TEXT` (default `PROSPEKTOR_DATABASE_URL`) | Migrate the schema back. A manual, reviewed action: it drops data. |

The `migrate` service runs `db bootstrap` and then `db upgrade` on every deploy. The four roles and
their passwords are covered in [configuration](../self-hosting/configuration.md).

## prospektor-api-v2

```text
prospektor-api-v2
```

Starts the API with uvicorn. It takes no options; it is configured by environment variables, among
them `PROSPEKTOR_API_HOST` (default `127.0.0.1`), `PROSPEKTOR_API_PORT` (default `8220`) and
`PROSPEKTOR_API_WORKERS` (default `2`). It exits with a message naming each missing or invalid
variable. See [configuration](../self-hosting/configuration.md).

## prospektor-worker

```text
prospektor-worker --queues QUEUES [--module MODULE ...]
```

| Option | Meaning |
| --- | --- |
| `--queues QUEUES` | Required. Comma-separated queue names, e.g. `enrich,sync`. |
| `--module MODULE` | A module whose task handlers to register. Repeat it for several. |

The deployment runs three workers:

```sh
prospektor-worker --queues search --module prospektor.workers.search
prospektor-worker --queues crawl --module prospektor.workers.crawl
prospektor-worker --queues enrich,sync \
  --module prospektor.workers.enrich --module prospektor.workers.website \
  --module prospektor.workers.exports --module prospektor.integrations.push \
  --module prospektor.integrations.inbound --module prospektor.integrations.pull \
  --module prospektor.workers.source_purge
```

`PROSPEKTOR_LOG_LEVEL` sets the log level (default `INFO`). What each queue carries is in
[queues and workers](../architecture/queues-and-workers.md).

## prospektor-scheduler

```text
prospektor-scheduler [--healthcheck]
```

| Option | Meaning |
| --- | --- |
| `--healthcheck` | Exit 0 if this scheduler is healthy, 1 if not. The container's health check. |

Without options it runs the scheduler until stopped. Run exactly one per deployment.
