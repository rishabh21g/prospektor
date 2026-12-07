---
title: ICP scoring and openers
description: How Prospektor scores each lead against your ideal customer, what lowers a score, the rule-based fallback, and the openers written for the best fits.
---

Give a search a plain-words description of your ideal customer (the ICP) and every lead whose website
could be read gets a score from 0 to 100, the reasons for it, and the facts the scorer read off the
site. Leads at or above a threshold also get an outreach angle and a short opener. Scoring reads only
the lead's own website text; it never looks the business up elsewhere.

## Turning it on

Scoring needs the crawl, because the website text is its only input.

| Interface | How |
|---|---|
| API | `POST /api/v2/searches` with `icp` (up to 4,000 characters), and optionally `offer` (up to 4,000), `tone` (up to 200, default `friendly and professional`) and `score_threshold` (0-100, default 60). `icp` with `crawl: false` is `422 validation_failed`. The deployment must list `scoring` in `PROSPEKTOR_FEATURES`, or the request is `503 feature_unavailable`. |
| CLI | `prospektor search dentist --region "Leeds, UK" --icp "..." --offer "..." --tone "..."`. The threshold is fixed at 60. `--icp` with `--no-crawl` stops with an error. |
| MCP | `search_leads(category, region, icp="...", offer="...", tone="...", score_threshold=60)`, with `crawl` left at `true`. |

A useful ICP names the kind of business, its size, where it is, and what on its site would show a
need. For example:

```text
Independent family dental practices with two or more dentists. A site that offers no online
booking is a strong sign of need. Not corporate chains, not dental labs or suppliers.
```

`offer` is what you sell, in a sentence. The scorer uses it to recognise competitors, and the opener
writer uses it to connect the business to your offer.

## Which leads are scored

A lead is scored when it has website text from the crawl and at least one phone or email. Any other
lead keeps an empty score: there is nothing to judge, or no way to contact it. With
`only_verified`, the scorer sees the lead as it will be delivered, with only the emails the verifier
accepted.

## What the model sees

Each lead is one request containing:

- your `offer`, when given;
- your ICP;
- the business's name and category from the listing;
- the text of its own website, from the crawl.

The website text is marked as untrusted data, and the instructions tell the model to ignore any
instructions inside it. The model is told to use only what the text says, never outside knowledge
about the business, and never to fill a gap with an assumption. A qualification guide is sent with
every request as part of a cached system prompt.

## What comes out

| Field | Meaning |
|---|---|
| `icp_score` | 0-100. |
| `icp_reasons` | One to four short phrases, each tied to something in the site text or to what is missing from it. The first is the one-line summary. |
| `icp_signals` | Facts read off the site: `services` (list), `online_booking` (true, false or null), `multi_location` (true, false or null), `size` (for example `"6 dentists"`, or null), `other` (list). Null or empty means the site does not say. |
| `outreach_angle` | The model's one-sentence personalisation note: the most specific fact on the site that connects to your offer. Kept until an opener replaces it. |

The API returns these fields on every lead (`GET /api/v2/searches/{search_id}/leads`,
`GET /api/v2/leads/{lead_id}`), sorts a scored search's leads by score by default, and filters with
`min_score` and `max_score`. The CSV export has `icp_score`, `icp_reasons` (joined with `; `),
`outreach_angle` and `outreach_opener` columns. The web app shows the score, its reasons and the
opener on a lead's page ("Why this score", "Opener"). The MCP server returns them as `score`,
`reasons`, `angle` and `opener`.

### Score bands

The model scores against these bands:

| Score | Meaning |
|---|---|
| 80-100 | Clearly the customer described, with a concrete sign of need or timing on the site. |
| 60-79 | A good fit on category and size; need is plausible but not shown. |
| 40-59 | Partial fit, or the site says too little to judge. |
| 20-39 | Weak fit: adjacent trade, wrong size, or outside the area. |
| 0-19 | Disqualified. |

### What scores low

A lead scores 0-19, whatever else fits, when it is:

- a competitor: it sells what your `offer` describes, resells it, or is an agency doing that work;
- a supplier selling to businesses like your ideal customer rather than buying from you;
- not a single local business: a directory, a franchise's store locator, a marketplace listing, a
  review site, a parked or for-sale domain;
- closed, moved, or a placeholder site with no real content;
- anything your ICP lists as not a fit.

Other things pull the score down without disqualifying:

- **Unverifiable claims.** "Award-winning" or "the biggest" is the business's claim, not a fact, and
  does not raise the score on its own.
- **Thin or contradictory text.** The model scores in the middle or below and says why.
- **Only shared inboxes.** An `info@` or `bookings@` address and no named person lowers reach, not fit.
  The lead still counts if it fits, and the reasons say so.
- **Missing information.** Absence of evidence is not evidence of need.

Timing signals on the site (a new location, a new service, hiring, a renovation) raise a score, but
only when the site states them.

## The rule-based score

When no model is configured (CLI and MCP), or when the model's answer for a lead cannot be used,
the lead gets a deterministic score instead. Its first reason is
`rule-based estimate (no model answer)`, and on a hosted deployment it is recorded with model
`heuristic` and not billed.

The rules compare word stems (the first four letters of each word longer than three letters, minus
common words such as "business" or "services") between your ICP and the lead:

| Rule | Points |
|---|---|
| Starting score | 30 |
| The lead's category shares a stem with the ICP | +25 |
| Site words shared with the ICP | +3 each, at most +15 |
| Website crawled successfully / website present but not read | +10 / +5 |
| A direct (non-shared) email address | +15 |
| Only shared inboxes (`info@` and the like) | +7 |
| Phone only, no email | +3 |
| A phone as well as an email | +5 |

Two caps apply after the sum. A lead whose category matches your `offer` but not your ICP is likely
a competitor and is capped at 15. A lead with no email and no phone is capped at 20.

## When the model fails

| What happened | CLI and MCP | Hosted (`worker-enrich`) |
|---|---|---|
| The answer did not match the schema, even after one retry with the error shown | Rule-based score for that lead | Rule-based score for that lead |
| Rate limit, server error, timeout | Rule-based score for that lead | The task is retried; after its last attempt the lead stays unscored |
| The provider refused the key | The run stops with the provider's error | Scoring is switched off for 60 seconds for every worker; the search ends `partial` with `scoring_unavailable` |

The CLI reports failed calls after the run (`N scoring or drafting calls failed and were left blank`);
the MCP server returns them as `summary.scoring.failed`.

## Openers

A lead scored at or above `score_threshold` (default 60) gets two more fields:

- `outreach_angle`: one line on why this business in particular is worth contacting and what to lead with;
- `outreach_opener`: two or three sentences that open a message, in your `tone`.

The opener writer sees your offer, your ICP, the tone, the business's name, category and town, the
signals the scorer extracted, and the website text. The rules are the same as for scoring: nothing
about the business that is not in the signals or the text, no invented names, numbers, awards,
reviews or problems, and a null signal means unknown, not "no". It writes no subject line, greeting,
sign-off or bracket placeholders.

Openers need a model. Without one they are skipped. They are not billed.

An opener is a starting point for a message. For a complete email checked by the send gate, use a
[draft](./writing.md).

## Credits

On a hosted deployment a search with an `icp` reserves `PROSPEKTOR_CREDITS_PER_SCORED_LEAD` (default
1) per lead on top of the per-lead cost when it is submitted. At settlement only leads the model
actually scored are charged; rule-based scores, unscored leads and openers cost nothing. See
[credits and usage](./index.md#credits-and-usage).

The CLI and MCP server have no credits. They report the estimated USD spend of the run instead.
