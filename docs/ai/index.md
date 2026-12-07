---
title: AI features
description: What the AI steps do, how to point them at Anthropic, OpenAI, OpenRouter or a local model, and what happens without one.
---

Prospektor uses a language model for five optional steps. Every step works without a model: it falls
back to rules or a template, so a search never fails because no model is configured. The model only
ever reads text Prospektor collected itself (the business's own website, the listing, your own site),
and the prompts forbid it from adding facts that are not in that text.

## The steps

| Step | What it does | Page |
|---|---|---|
| ICP scoring | Scores each lead 0-100 against your description of the ideal customer, with reasons and the facts it read. | [Scoring](./scoring.md) |
| Openers | Writes an outreach angle and a two-to-three sentence opener for each lead at or above the score threshold (60 by default). | [Scoring](./scoring.md#openers) |
| Email drafts | Writes a first cold email for one lead, grounded in its crawled facts, optionally with a three-email sequence. A deterministic send gate checks every draft. | [Writing](./writing.md) |
| ICP from your website | Reads a few pages of your own site and returns your product, offer, target categories and regions, tone, disqualifiers, and a ready `icp` text. | [ICP from your website](./icp-from-website.md) |
| Website pick | When a business has no website on record and the rules cannot tell which web search result is its own site, asks the model to choose one (or none). | below |

Where each step is available:

| Step | API | CLI | MCP server |
|---|---|---|---|
| ICP scoring and openers | `icp`, `offer`, `tone`, `score_threshold` on `POST /api/v2/searches` | `--icp`, `--offer`, `--tone` | `search_leads(icp=…, offer=…, tone=…, score_threshold=…)` |
| Email drafts | `POST /api/v2/leads/{lead_id}/draft` | `--draft`, `--sender-name` | `draft_email` |
| ICP from your website | `POST /api/v2/ai/icp-from-site` | `--icp-from` | `build_icp` |
| Website pick | the `website` stage, when `PROSPEKTOR_WEBSITE_SEARCH=1` | no | no |

## Choosing a provider

`PROSPEKTOR_AI_PROVIDER` selects the model provider:

| Value | Behaviour |
|---|---|
| `auto` or unset (default) | Anthropic when an Anthropic key is set; otherwise the OpenAI-compatible client when an OpenAI key or `PROSPEKTOR_AI_BASE_URL` is set; otherwise no model. |
| `anthropic` | Anthropic's Messages API. Needs an Anthropic key. |
| `openai` | Any OpenAI-compatible `/chat/completions` endpoint: OpenAI, OpenRouter, a gateway, Ollama, LM Studio. Needs an OpenAI key or `PROSPEKTOR_AI_BASE_URL`; a local server needs no key. |
| `none`, `off` or `disabled` | No model. |

Any other value logs a warning and turns the AI steps off.

In `auto` mode an Anthropic key wins over `PROSPEKTOR_AI_BASE_URL`. When you point Prospektor at an
OpenAI-compatible endpoint, set `PROSPEKTOR_AI_PROVIDER=openai` explicitly: otherwise a leftover
Anthropic key in the environment selects Anthropic, and the base URL is sent to the Anthropic client.

| Variable | Default | Meaning |
|---|---|---|
| `PROSPEKTOR_AI_PROVIDER` | `auto` | See above. |
| `PROSPEKTOR_AI_MODEL` | `claude-haiku-4-5` (anthropic), `gpt-4o-mini` (openai) | The model id your provider expects. Set it for any server other than OpenAI. |
| `PROSPEKTOR_AI_BASE_URL` | `https://api.openai.com/v1` for the openai provider | The OpenAI-compatible endpoint. OpenRouter: `https://openrouter.ai/api/v1`. Ollama: `http://localhost:11434/v1`. |
| `PROSPEKTOR_ANTHROPIC_API_KEY` | none | Anthropic key. `ANTHROPIC_API_KEY` is accepted as a fallback. |
| `PROSPEKTOR_OPENAI_API_KEY` | none | Key for the OpenAI-compatible endpoint, sent as `Authorization: Bearer`. `OPENAI_API_KEY` is accepted as a fallback. |
| `PROSPEKTOR_AI_EFFORT` | none | Anthropic only: the output effort (`low`, `medium`, `high`) for models that accept it. Leave it empty for models that do not. |
| `PROSPEKTOR_AI_PRICES` | none | Extra prices for cost estimates, as JSON: `{"model-prefix": [usd_in_per_million, usd_out_per_million]}`. A malformed value is ignored with a warning. |

The OpenAI-compatible client adapts to servers that reject a field: when a server refuses
`response_format`, it stops sending it and asks for JSON in the prompt instead; when a server wants
`max_completion_tokens` instead of `max_tokens`, it switches. Every answer is validated against a
schema, and an invalid one is retried once with the error shown to the model.

### Examples

Anthropic:

```sh
PROSPEKTOR_ANTHROPIC_API_KEY=sk-ant-...
# optional; this is the default
PROSPEKTOR_AI_MODEL=claude-haiku-4-5
```

OpenAI:

```sh
PROSPEKTOR_AI_PROVIDER=openai
PROSPEKTOR_OPENAI_API_KEY=sk-...
PROSPEKTOR_AI_MODEL=gpt-4o-mini
```

OpenRouter:

```sh
PROSPEKTOR_AI_PROVIDER=openai
PROSPEKTOR_AI_BASE_URL=https://openrouter.ai/api/v1
PROSPEKTOR_OPENAI_API_KEY=sk-or-...
PROSPEKTOR_AI_MODEL=openai/gpt-4o-mini
```

Ollama on your machine (LM Studio works the same way with its own port, usually `http://localhost:1234/v1`):

```sh
PROSPEKTOR_AI_PROVIDER=openai
PROSPEKTOR_AI_BASE_URL=http://localhost:11434/v1
PROSPEKTOR_AI_MODEL=llama3.1
```

Inside Docker, `localhost` is the container itself. Point a containerised worker at the host's model
server with the host's address instead (for example `http://host.docker.internal:11434/v1` on Docker
Desktop).

Small local models follow the JSON schemas less reliably than hosted ones. A lead whose answer cannot
be used falls back to the rule-based score, so a weak model costs accuracy, not results.

## Which process needs the variables

| Where | What runs there |
|---|---|
| `api` | Email drafts (`POST /api/v2/leads/{lead_id}/draft`), written during the request. |
| `worker-enrich` | ICP scoring (`lead.score`), openers (`lead.opener`), the website pick (`website` stage) and ICP-from-website jobs (`ai.icp_from_site`), all on the `enrich` queue. |
| CLI and MCP server | Everything, in-process, from the same environment variables. No account and no database. |

`compose.yml` passes the AI variables to `api` and `worker-enrich`. To accept `icp` on a search, the
`api` must also list `scoring` in `PROSPEKTOR_FEATURES`; otherwise `POST /api/v2/searches` with an `icp`
answers `503 feature_unavailable`. See [configuration](../self-hosting/configuration.md).

`worker-enrich` also reads three tuning variables for its model calls:

| Variable | Default | Meaning |
|---|---|---|
| `PROSPEKTOR_AI_CONCURRENCY` | `8` | Model requests in flight per worker process. |
| `PROSPEKTOR_AI_RATE_PER_S` | `20` | Target requests per second to the provider. |
| `PROSPEKTOR_AI_MAX_TOKENS` | `600` | Output cap for scoring, openers and the website pick. |

## Without a model

| Step | What you get instead | Cost |
|---|---|---|
| ICP scoring, CLI and MCP | A rule-based score from category and site words and how reachable the lead is. Reasons start with `rule-based estimate (no model answer)`. The run carries an `ai_off` warning. | free |
| ICP scoring, hosted | `worker-enrich` with no model leaves the score step out. A lead the model fails (an unusable answer) gets the rule-based score, recorded with model `heuristic` and not billed. | free |
| Openers | Skipped: an opener needs a model. | free |
| Email drafts | A plain template naming only the business's name, kind and place, plus your offer. `generated_by: "template"`. | free |
| ICP from your website | A profile built from your home page's title and meta description, with no target categories. `generated_by: "heuristic"`. | free |
| Website pick | No pick: a lead the rules could not match keeps no website. | free |

If the provider refuses the platform's key on a hosted deployment, `worker-enrich` stops calling it for
a minute (a circuit shared by every worker) and the search ends `partial` with error code
`scoring_unavailable`. A rate limit or provider outage is retried by the task instead.

## Credits and usage

On a hosted deployment, model work is billed in credits and counted on the organisation's usage
counters. The CLI and MCP server have no credits; they print or return what the run spent.

| Charge | Variable | Default |
|---|---|---|
| A lead the model scored | `PROSPEKTOR_CREDITS_PER_SCORED_LEAD` | 1 |
| A model-written email draft, and again for its sequence | `PROSPEKTOR_CREDITS_PER_DRAFT` | 1 |
| Openers, ICP from your website, rule-based scores, template drafts | none | 0 |

Draft charges go on the credit ledger with metric `draft`. `GET /api/v2/credits` returns the costs in
force.

Every model call adds to these daily counters (`GET /api/v2/usage`):

| Counter | Meaning |
|---|---|
| `ai_requests` | Requests sent to the provider. Carries the estimated USD cost. |
| `ai_input_tokens`, `ai_output_tokens` | Uncached input and output tokens. |
| `ai_cache_read_tokens`, `ai_cache_write_tokens` | Prompt-cache tokens. Anthropic calls cache the system prompt. |
| `drafts` | Drafts written, by API key. |
| `credits_spent` | Credits charged. |

Each AI counter's `source` is `{step}:{provider}/{model}`, for example `score:anthropic/claude-haiku-4-5`.
The steps are `score`, `opener`, `draft` and `icp_from_site`. Group by it with
`GET /api/v2/usage?from=2026-12-01&to=2026-12-31&group_by=source`.

### Cost estimates

The USD figures come from a built-in price table matched on the start of the model id, with the
longest match winning:

| Model prefix | USD per million input tokens | USD per million output tokens |
|---|---|---|
| `claude-haiku-4-5` | 1.00 | 5.00 |
| `claude-haiku-5-5` | 0.10 | 0.50 |
| `claude-sonnet-5-5` | 2.00 | 10.00 |
| `claude-opus-5-5` | 4.00 | 20.00 |

Cache reads count at 0.1 times the input price and cache writes at 1.25 times. A model with no price
(any OpenAI, OpenRouter or local model, unless you add it) is estimated at zero. Add or override
prices with `PROSPEKTOR_AI_PRICES`:

```sh
PROSPEKTOR_AI_PRICES='{"gpt-4o-mini": [0.15, 0.6], "openai/gpt-4o-mini": [0.15, 0.6]}'
```

The CLI prints the run's estimate after scoring (`Scored 42 leads and drafted 9 openers ($0.03)`);
the MCP server returns it as `summary.scoring.cost_usd` and, for `build_icp` and `draft_email`, as
`usage.est_cost_usd`.

## Rate limits

The AI endpoints (`POST /api/v2/ai/icp-from-site` and `POST /api/v2/leads/{lead_id}/draft`) use the
rate class `ai`, because each request may be a model call on the platform's key. Limits are
`rate_per_minute/burst`:

| Variable | Default |
|---|---|
| `PROSPEKTOR_RL_AI_KEY` | `30/10` |
| `PROSPEKTOR_RL_AI_USER` | `30/10` |
| `PROSPEKTOR_RL_AI_ORG` | `120/40` |

See [the API overview](../api/overview.md) for the headers a limited request returns.

## Website pick

With `PROSPEKTOR_WEBSITE_SEARCH=1` and a web search key (see [discovery sources](../providers/discovery-sources.md)),
the `website` stage looks up a business that has no website on record. Rules accept a result whose
domain spells the business's name with its phone or place beside it. When the rules cannot decide,
up to five plausible results go to the model with the business's name, category, address and phone.
The model may answer "none"; a pick is accepted only at confidence 0.8 or higher, because a wrong
website would attach someone else's emails to the lead. Directories, review and booking sites,
social networks, marketplaces and store locators are never picked.
