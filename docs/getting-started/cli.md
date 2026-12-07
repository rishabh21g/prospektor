---
title: Command line
description: Install the prospektor CLI, run a search, and write the leads to CSV or JSON on your own machine.
---

The `prospektor` command runs a whole search on your machine: it finds the businesses of a category
in a region from Overture Maps, reads each business's own website for emails and phones, and writes
the result to a CSV or JSON file. No account, no server, no credits. Every option is in the
[CLI reference](../reference/cli.md).

## Install

You need [uv](https://docs.astral.sh/uv/). Prospektor requires Python 3.14; uv downloads it if you
do not have it.

Run it without installing:

```sh
uvx --from git+https://github.com/rishabh21g/prospektor prospektor --help
```

Install it as a tool, so `prospektor` and `prospektor-mcp` are on your `PATH`:

```sh
uv tool install git+https://github.com/rishabh21g/prospektor
prospektor --help
```

Or work from a checkout:

```sh
git clone https://github.com/rishabh21g/prospektor
cd prospektor
uv sync
uv run prospektor --help
```

The base install is all the CLI and the MCP server need. Two extras add more:

| Extra | Adds | When |
|---|---|---|
| `server` | FastAPI, Postgres, Redis and queue libraries | Only to run the API, workers and admin commands. `uv sync` in a checkout includes it. |
| `browser` | Playwright | For `--browser`: from a checkout, `uv sync --extra browser`, then `uv run playwright install chromium`. |

## First search

```sh
prospektor search dentist --region "Sydney NSW" --limit 50
```

The first run in a region downloads its slice of Overture Maps, which takes about a minute. Then it
crawls each business's website politely (robots.txt is respected), writes `leads.csv` and prints a
summary: records found, how many have a website, phone and email before and after the crawl, and
crawl outcomes.

More examples:

```sh
# Several categories, a circle around a point (a radius is required with lat,lng)
prospektor search "plumber,electrician" --region=-33.87,151.21 --radius 15km

# JSON instead of CSV
prospektor search cafe --region "Leeds, UK" --out cafes.json

# Listings only, no website crawl: fast, fewer emails
prospektor search florist --region "Austin, Texas" --no-crawl

# Verify every email and keep only the ones the verifier accepted
MILLIONVERIFIER_API_KEY=... prospektor search dentist --region "Sydney NSW" --only-verified
```

The first time you run a search, a one-line reminder about outreach law is printed. You are
responsible for how you contact the businesses.

## Output

`--out` picks the file; a `.json` name writes JSON, anything else CSV (default `leads.csv`).
`--format csv|json` overrides the extension.

CSV columns, one row per business:

| Column | Meaning |
|---|---|
| `name`, `category`, `website` | The business. |
| `phones`, `emails` | Values separated by `; `. |
| `email_types` | Per email: `generic` (a shared inbox such as info@), `personal` (only with `--include-personal`) or `other`. |
| `email_mx` | `yes`, `no` or `unknown`: whether the email's domain accepts mail. |
| `email_verified`, `email_verified_by` | The verifier's answer and which verifier gave it. Blank unless you verify. |
| `email_sources`, `phone_sources` | Where each value came from: the website page it was read on, `overture`, `overture+site` (in the listing and confirmed on the site), or the finder that found it. |
| `email_fetched`, `phone_fetched` | When each value was read. |
| `icp_score`, `icp_reasons` | With `--icp`: the 0-100 fit and the reasons. |
| `outreach_angle`, `outreach_opener` | With `--icp` and a model: a drafted angle and opener for leads scoring 60 or more. |
| `address`, `locality`, `postcode`, `region`, `country`, `lat`, `lng` | Where it is. |
| `socials` | Social profile links found on the site. |
| `confidence` | The listing's confidence (0-1). |
| `crawl_status` | `ok`, `robots`, `blocked`, `error`, or blank when not crawled. |
| `id` | The lead's id. |
| `draft_subject`, `draft_body` | With `--draft`: added after the others. |

JSON writes the full lead objects: each contact with its source, page, kind, MX result, verifier
result and fetch date.

## Interrupt and resume

Press Ctrl-C to stop. Nothing is written for that run, but every website already crawled is cached,
so running the same command again resumes where it stopped. Crawled sites and verifier answers are
reused for 30 days.

## Data directory

`PROSPEKTOR_HOME` (default `~/.prospektor`) holds:

| Path | Contents |
|---|---|
| `geocode.json` | Place names already looked up. |
| `overture/` | Overture Maps extracts per region, and the current release. |
| `crawl.sqlite` | Crawled websites. |
| `verify.sqlite` | Verifier answers. |
| `suppression.txt` | The suppression list, as hashes. |

Delete a cache file to start that cache fresh. Keep `suppression.txt`.

## Suppression

Emails and domains on the suppression list never appear in output, and a suppressed website is never
crawled.

```sh
prospektor suppress add jane@example.com
prospektor suppress add example.com      # every address on the domain, subdomains included
prospektor suppress remove example.com
prospektor suppress list                 # counts and SHA-256 hashes
```

Only hashes are stored, so `list` cannot show the original values. Adding a value again tells you
whether it was already there. Shared hosts such as `facebook.com` or `com.au` cannot be suppressed as a
whole.

## Email finders and verifiers

Set keys in the environment. A `PROSPEKTOR_` prefix is accepted on every name.

- Verifiers: `MILLIONVERIFIER_API_KEY`, `ZEROBOUNCE_API_KEY`, `NEVERBOUNCE_API_KEY`. `--verify` checks
  every email; `--only-verified` keeps only accepted ones.
- Finders: `ANYMAILFINDER_API_KEY`, `ICYPEAS_API_KEY`, `HUNTER_API_KEY`, `FINDYMAIL_API_KEY`,
  `PROSPEO_API_KEY`. With a key and a verifier key set, a business whose site published no email is
  put to the finders, cheapest first (on by default; `--no-find-emails` turns it off). Findymail and
  Prospeo look up named people and are asked only with `--include-personal`.
- `PROSPEKTOR_EMAIL_FINDERS` and `PROSPEKTOR_EMAIL_VERIFIERS` pick and order them.

See [the waterfall](../providers/waterfall.md).

## AI options

| Option | Does |
|---|---|
| `--icp TEXT` | Score each lead 0-100 against your ideal customer, using only its own website text. Needs the crawl. |
| `--offer TEXT` | What you sell; used in openers and drafts. |
| `--tone TEXT` | Tone of openers and drafts (default `friendly and professional`). |
| `--icp-from URL` | Read your own website to fill `--icp`, `--offer` and `--tone`. Values you pass yourself win. |
| `--draft` | Write a first email for each lead scoring 60 or more; adds `draft_subject` and `draft_body`, only for drafts that pass the send gate. Needs `--icp` or `--icp-from`. |
| `--sender-name TEXT` | Your name, to sign drafts. |

```sh
export PROSPEKTOR_ANTHROPIC_API_KEY=sk-ant-...
prospektor search dentist --region "Sydney NSW" --limit 50 \
  --icp-from example.com --draft --sender-name "Sam"
```

The model comes from the environment: `PROSPEKTOR_ANTHROPIC_API_KEY`, `PROSPEKTOR_OPENAI_API_KEY`, or
`PROSPEKTOR_AI_BASE_URL` for any OpenAI-compatible server, including a local Ollama. With no model,
`--icp` gives a rule-based score, openers are skipped, drafts use a plain template, and `--icp-from`
reads only the site's title and description. The summary line shows what scoring cost.

See [AI features](../ai/index.md), [scoring](../ai/scoring.md), [grounded drafts](../ai/writing.md)
and [ICP from your website](../ai/icp-from-website.md).
