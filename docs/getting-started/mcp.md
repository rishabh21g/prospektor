---
title: MCP server
description: Add Prospektor to Claude Code, Claude Desktop or Cursor and find leads from a chat.
---

The MCP server runs the whole search pipeline on your machine, over stdio. There is no account and
no server to run: your MCP client starts `prospektor-mcp` with `uvx`, and the keys you give it stay in
its environment. You need [uv](https://docs.astral.sh/uv/) installed; `uvx` downloads Python 3.14
and Prospektor the first time it runs.

## Claude Code

One command:

```sh
claude mcp add prospektor -- uvx --from git+https://github.com/rishabh21g/prospektor prospektor-mcp
```

- Add `-s user` to make it available in every project, not just the current one.
- Add `-e NAME=value` once per key, before the `--`:

```sh
claude mcp add prospektor -s user \
  -e PROSPEKTOR_ANTHROPIC_API_KEY=sk-ant-... \
  -e MILLIONVERIFIER_API_KEY=... \
  -- uvx --from git+https://github.com/rishabh21g/prospektor prospektor-mcp
```

### As a plugin

The repository is also a Claude Code plugin marketplace:

```text
/plugin marketplace add rishabh21g/prospektor
/plugin install prospektor@prospektor
```

The plugin bundles the MCP server and a skill (`skills/prospektor/SKILL.md`) that tells Claude when to
use the tools and how to read their results. Its files are
[`.claude-plugin/marketplace.json`](https://github.com/rishabh21g/prospektor/blob/main/.claude-plugin/marketplace.json),
[`.claude-plugin/plugin.json`](https://github.com/rishabh21g/prospektor/blob/main/.claude-plugin/plugin.json) and the root
[`.mcp.json`](https://github.com/rishabh21g/prospektor/blob/main/.mcp.json). The plugin's server reads the keys listed in `.mcp.json` from the
environment Claude Code was started in: `ANTHROPIC_API_KEY`, the email finder and verifier keys (with
or without the `PROSPEKTOR_` prefix), `PROSPEKTOR_EMAIL_FINDERS` and `PROSPEKTOR_EMAIL_VERIFIERS`.

## Claude Desktop

Edit the config file and restart Claude Desktop:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Claude Desktop does not search your shell's `PATH`, so give the absolute path to `uvx` (find it with
`which uvx`, or `where uvx` on Windows):

```json
{
  "mcpServers": {
    "prospektor": {
      "command": "/absolute/path/to/uvx",
      "args": ["--from", "git+https://github.com/rishabh21g/prospektor", "prospektor-mcp"],
      "env": {
        "PROSPEKTOR_ANTHROPIC_API_KEY": "sk-ant-...",
        "MILLIONVERIFIER_API_KEY": "..."
      }
    }
  }
}
```

## Cursor

Put this in `~/.cursor/mcp.json` (every project) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "prospektor": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/rishabh21g/prospektor", "prospektor-mcp"],
      "env": {
        "PROSPEKTOR_ANTHROPIC_API_KEY": "${env:PROSPEKTOR_ANTHROPIC_API_KEY}"
      }
    }
  }
}
```

## Keys

Every key is optional. Without any, the server still finds businesses, reads their websites, and
scores leads with rules. Each key's `PROSPEKTOR_` name is read first; the plain name is accepted as a
fallback.

| What | Variables |
|---|---|
| AI model (scoring, openers, drafts, reading your own site) | `PROSPEKTOR_ANTHROPIC_API_KEY`, or `PROSPEKTOR_OPENAI_API_KEY`, or `PROSPEKTOR_AI_BASE_URL` for any OpenAI-compatible server (a local Ollama needs no key). `PROSPEKTOR_AI_PROVIDER` and `PROSPEKTOR_AI_MODEL` pick explicitly. See [AI features](../ai/index.md). |
| Email finders | `ANYMAILFINDER_API_KEY`, `ICYPEAS_API_KEY`, `HUNTER_API_KEY`, `FINDYMAIL_API_KEY`, `PROSPEO_API_KEY` |
| Email verifiers | `MILLIONVERIFIER_API_KEY`, `ZEROBOUNCE_API_KEY`, `NEVERBOUNCE_API_KEY` |
| Order | `PROSPEKTOR_EMAIL_FINDERS`, `PROSPEKTOR_EMAIL_VERIFIERS` (default `auto`: every provider with a key, cheapest first). See [the waterfall](../providers/waterfall.md). |
| Data directory | `PROSPEKTOR_HOME` (default `~/.prospektor`): caches, map data extracts and the suppression list. |

Finders are asked only for a business whose website published no address, and only when a verifier
key is set too: a found address is kept once the verifier accepts it.

## Tools

### `estimate_leads`

Counts the businesses of a category in a region without crawling. Returns the resolved region, the
matched categories, the number of unique businesses, how many already have a website, phone or email,
and `crawlable_websites`. A few seconds, or about a minute the first time a region's map data downloads.

| Argument | Type | Notes |
|---|---|---|
| `category` | string | Plain words, e.g. `dentist`. Comma-separate several. |
| `region` | string | A place (`Sydney NSW`, `Leeds, UK`) or `lat,lng`. |
| `radius_km` | number | A circle around the region's centre. Required with `lat,lng`. |

### `search_leads`

Finds the businesses, reads their websites, and returns a summary and up to `limit` leads. Each phone
and email carries its `source` (`overture`, `crawl` with the `page` it was read on, or the finder
that found it); emails also carry `kind` (`generic` or `other`) and `mx`.

| Argument | Type | Default | Notes |
|---|---|---|---|
| `category`, `region`, `radius_km` | | | As for `estimate_leads`. |
| `limit` | integer | 50 | 1 to 200, best data confidence first. |
| `crawl` | boolean | true | Visit each business's website. `false` is much faster. |
| `icp` | string | | Your ideal customer in plain words. Each lead whose site could be read gets a `score` (0-100) and `reasons`. Needs `crawl`. |
| `offer` | string | | What you sell; used for the openers. |
| `tone` | string | `friendly and professional` | Tone of the openers. |
| `score_threshold` | integer | 60 | Leads at or above it get an `angle` and an `opener`. |
| `verify` | boolean | false | Ask the verifiers about every email; each gets `verification` and `verified_by`. |
| `only_verified` | boolean | false | Verify, then keep only the emails the verifier accepted. |

With `icp` and no model configured, leads get a rule-based score and no openers. With a model, the
score and opener come from the model. See [scoring](../ai/scoring.md).

With crawling on, allow roughly 1 to 3 minutes per 50 leads on a first run; repeat runs are served
from the cache. Progress is reported while it runs.

### `enrich_site`

Crawls one website (the given page plus its contact and about pages) and returns the emails and
phones it publishes, each with the page it was found on, and a `status`: `ok`, `robots`, `blocked`
or `error`.

| Argument | Type | Notes |
|---|---|---|
| `url` | string | The business's own site. |
| `country` | string | Two-letter code, used to normalise local phone numbers. |

### `build_icp`

Reads your own website and returns `product`, `offer`, `target_categories`, `target_regions`, `tone`,
`disqualifiers`, a ready `icp` text to pass to `search_leads`, `pages_read`, `generated_by` (`model`
or `heuristic`) and the tokens used. See [ICP from your website](../ai/icp-from-website.md).

| Argument | Type | Notes |
|---|---|---|
| `url` | string | Your own website. |

### `draft_email`

Drafts a short first email to one business, grounded only in what is known about it, and runs the
send gate over it. Returns `subject`, `body`, `facts_used`, `gate` (`passed`, `issues`),
`generated_by` (`model` or `template`), `website_read` (the crawl status), `sequence` and the tokens
used. Nothing is sent. A website on your suppression list is refused. See
[grounded drafts](../ai/writing.md).

| Argument | Type | Default | Notes |
|---|---|---|---|
| `name` | string | | Required. The business's name. |
| `offer` | string | | What you sell, in a sentence. |
| `category` | string | | Kind of business. |
| `locality` | string | | Town or suburb. |
| `website` | string | | Read so the email can rest on what the site says. |
| `notes` | list of strings | | Facts you know about the business, one per item. |
| `sender_name` | string | | Name to sign with. |
| `tone` | string | `friendly and professional` | |
| `sequence` | boolean | false | Also write a three-email sequence (needs a model). |

## Example prompts

- "How many plumbers are there within 20 km of Leeds, and how many have a website?"
- "Find 30 dentists in Sydney NSW with an email address. Put them in a table."
- "Read example.com and work out who we sell to, then find 50 of those businesses in Austin, Texas,
  scored against that."
- "What emails does https://www.example.com publish?"
- "Draft a first email to Smile Dental in Bondi from Sam, offering online booking set-up."

## What it does not do

- It runs only on your machine, with no account, no credits and no dashboard. For a shared team
  setup, use [the web app](./hosted.md) or [self-host](../self-hosting/index.md).
- Businesses come from Overture Maps only. Google Places and the other keyed listing sources are
  server-side.
- It keeps no personal-looking addresses, so finders that look up named people (Findymail, Prospeo)
  are never asked.
- It never sends email.
