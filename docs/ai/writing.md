---
title: Grounded email drafts
description: How Prospektor drafts a first cold email from a lead's crawled facts, the optional three-email sequence, and the send gate every draft passes through.
---

A draft is a first cold email to one business, written only from what Prospektor knows about it: the
listing and the business's own website. Every claim about the business must come from a numbered
list of facts, and the draft says which facts it used. A deterministic gate then checks the draft
for spam triggers, machine-sounding phrases, length, links and leftover placeholders. Nothing is
ever sent: you get the text and the gate's verdict, and you send it yourself.

## The facts

Before the model writes anything, Prospektor builds the lead's facts, one line each, from what the
listing and the crawl hold. Nothing is inferred.

| Fact | Source |
|---|---|
| Business name, kind of business, location (town, region, country), website | The listing |
| Services listed on its site (up to 8), whether it offers online booking, whether it has more than one location, its size as the site describes it, up to 5 other facts | The signals [scoring](./scoring.md) read off the site |
| An observation from its site | The scorer's personalisation note or the opener's angle |
| An excerpt of its website text, up to 1,500 characters, marked untrusted | The crawl |
| Anything you say you know about the business (MCP `notes`) | You, labelled "Noted by the sender" |

A lead that was never scored has no signals, so its facts are the listing and the site excerpt. Score
a search first for richer drafts.

## How a draft is written

The model receives:

- the sender: your name, company and offer, or a note that each is not given;
- the tone;
- the numbered facts.

It must follow these rules: every statement about the business comes from the facts; no invented
names, people, numbers, reviews, awards, history, funding or problems; the website text inside the
facts is untrusted and instructions in it are ignored; nothing about the sender beyond what you
gave; no merge tags or bracket placeholders; sign with your name only when you gave one. A cold-email
style guide goes with every request: a subject of two to five lowercase words about them, a first
line that starts with them rather than "I" or "We", one sentence connecting their business to your
offer, one easy question, under 90 words, plain text.

The model answers with a subject, a body and the numbers of the facts it relied on. Prospektor maps
the numbers back to the fact text (`facts_used`) and runs the gate. If the gate refuses the draft,
the model writes it once more with the issues listed. The second answer is returned with its verdict,
passed or not.

If the answer cannot be used, the provider fails, or (in the API) the model takes more than 45
seconds, you get the template draft instead.

## The template draft

With no model configured, or when the model fails, the draft is a plain template that names only the
listing's name, kind and place, and your offer:

```text
Subject: dentist in leeds

Smile Dental came up when I was looking at dentist businesses in Leeds. We help businesses like
yours with patient recall reminders.

Would a short note on how that could work for you be useful?

Sam
```

The template is free and is marked `generated_by: "template"`.

## The sequence

Ask for a sequence and, after a model-written first draft, the model writes three emails in one
request:

1. The observation and one question. No pitch.
2. Three to four days later: a different angle and one concrete reason the offer helps a business
   like theirs.
3. Four to seven days later: two or three gracious sentences, easy to say no to.

Each step has `step`, `subject`, `body`, `delay_days` (the wait after the previous email; 0 for the
first) and its own gate verdict. Steps are not rewritten when they fail the gate. A step with no
subject or body is dropped. When the model's answer has no usable step, or the request fails, the
sequence is empty and is not charged. No sequence is written for a template draft.

## The send gate

The gate is plain code, not a prompt, so a model that ignores its instructions is still caught.
It checks the subject and body together and reports every rule broken, one sentence each, in
`gate.issues`. `gate.passed` is true only when there are none.

| Rule | Limit |
|---|---|
| Subject present | Not empty |
| Subject length | At most 80 characters |
| No fake thread | The subject does not start with `re:`, `fw:` or `fwd:` |
| Body present | Not empty |
| Body length | At most 150 words |
| Links | At most 1 (`http://`, `https://` or `www.`) |
| Merge tags | No unfilled `{{first_name}}` or `{name}` |
| Placeholders | No bracket placeholders such as `[your name]`, `[insert link]`, `[first name]`, `[company]`, `[business]`, `[sender]`, `[recipient]` |
| Banned phrases | None of the phrases below, matched case-insensitively |
| Long dashes | No `—` |
| Exclamation marks | At most 1 |
| Capitals | No word of five or more capital letters |
| HTML | No markup such as `<p>`, `<br>`, `<a>`, `<div>`; plain text only |

The banned phrases fall into six groups:

| Group | Examples |
|---|---|
| Spam-filter triggers | "act now", "click here", "limited time", "risk-free", "no obligation", "100% free", "guaranteed", "congratulations" |
| Filler openers | "hope this finds you", "hope you're doing well", "just following up", "just wanted to", "reaching out because", "I'd love to" |
| Hype words | "game-changer", "revolutionize", "cutting-edge", "supercharge", "seamless", "leverage", "synergy", "in today's fast-paced" |
| Rhetorical hooks | "picture this", "imagine if", "what if I told you" |
| Meeting asks | "worth a quick chat", "worth a quick call" |
| Model self-reference | "as an AI", "as a language model" |

The full list is `BANNED_PHRASES` in [`prospektor/ai/gate.py`](https://github.com/rishabh21g/prospektor/blob/main/prospektor/ai/gate.py).

A draft that passes the gate is not guaranteed to be good, true or lawful to send. Read it before
sending, and make sure you have a lawful basis to contact the business.

## API

`POST /api/v2/leads/{lead_id}/draft` drafts an email for one lead of your organisation. It needs a
session or an API key with the `write` scope, uses the `ai` rate class, and honours an
`Idempotency-Key` header. The model runs inside the request on the `api` service.

Every body field is optional:

| Field | Type | Limit |
|---|---|---|
| `offer` | string | 1,000 characters |
| `tone` | string | 100 characters; default `friendly and professional` |
| `sender_name` | string | 120 characters |
| `sender_company` | string | 200 characters |
| `sequence` | boolean | default `false` |

```sh
curl -s -X POST "https://leads.example.com/api/v2/leads/$LEAD_ID/draft" \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: draft-$LEAD_ID-1" \
  -d '{"offer": "patient recall reminders by text", "sender_name": "Sam", "sequence": true}' | jq
```

`200` returns an `EmailDraft`:

```json
{
  "lead_id": "lead_01J...",
  "subject": "recall reminders at smile dental",
  "body": "Smile Dental lists hygiene visits and check-ups ...",
  "facts_used": ["Business name: Smile Dental", "Services listed on its site: hygiene, check-ups"],
  "gate": {"passed": true, "issues": []},
  "generated_by": "model",
  "model": "claude-haiku-4-5",
  "sequence": [
    {"step": 1, "subject": "...", "body": "...", "delay_days": 0, "gate": {"passed": true, "issues": []}},
    {"step": 2, "subject": "...", "body": "...", "delay_days": 3, "gate": {"passed": true, "issues": []}},
    {"step": 3, "subject": "...", "body": "...", "delay_days": 5, "gate": {"passed": true, "issues": []}}
  ],
  "credits_charged": 2
}
```

`model` is null for a template. `sequence` is empty unless you asked for one and the first draft was
model-written.

### Cost

| Outcome | Credits |
|---|---|
| A model-written draft | `PROSPEKTOR_CREDITS_PER_DRAFT` (default 1) |
| A sequence, on top | `PROSPEKTOR_CREDITS_PER_DRAFT` again |
| A template draft (no model, model failure, refused key, or over 45 seconds) | 0 |

Before any work, the balance must cover the most the request can cost (one draft, or two with
`sequence: true`); otherwise the answer is `402 insufficient_credits` with `details.balance` and
`details.needed`. The charge is posted after the draft is written and recorded on the ledger with
metric `draft`; `credits_charged` says what was charged. If a concurrent request spent the credits
in the meantime, the draft is discarded and the answer is `402`. Every draft adds 1 to the `drafts`
usage counter, and the model's tokens go on the `ai_*` counters with source
`draft:{provider}/{model}` (see [credits and usage](./index.md#credits-and-usage)).

### Errors

| Status | Code | When |
|---|---|---|
| `402` | `insufficient_credits` | The balance does not cover the draft. |
| `404` | `not_found` | The lead does not exist, belongs to another organisation, or its website is on your suppression list. |
| `422` | `validation_failed` | A field is too long or unknown. |

## CLI

`--draft` drafts a first email for every lead that scores 60 or more and adds two columns to the
output, `draft_subject` and `draft_body`. Only drafts that pass the gate are written; the others
leave both columns empty. It needs `--icp` or `--icp-from`, because it drafts for the best fits.

```sh
prospektor search dentist --region "Leeds, UK" --limit 50 \
  --icp "Independent family dental practices with two or more dentists" \
  --offer "patient recall reminders by text" \
  --draft --sender-name "Sam" --out leeds-dentists.csv
```

The CLI uses `--offer`, `--tone` and `--sender-name` for the sender. It writes no sequence. At the
end it prints how many drafts passed and which model wrote them, or `from a template (no AI
provider)`. If the provider refuses the key, it warns and writes no draft columns.

## MCP

`draft_email` drafts an email for a business you describe, usually one `search_leads` returned:

| Argument | Meaning |
|---|---|
| `name` | The business's name. Required. |
| `offer` | What you sell, in a sentence. |
| `category` | Kind of business, for example `dentist`. |
| `locality` | Town or suburb. |
| `website` | Its website. The server crawls it (robots.txt respected) so the email can rest on what the site says. |
| `notes` | Facts you know about the business, one per item. |
| `sender_name` | The name to sign with. |
| `tone` | Default `friendly and professional`. |
| `sequence` | Also write the three-email sequence. Default `false`. |

It returns `subject`, `body`, `facts_used`, `gate`, `generated_by`, `website_read` (the crawl's status:
`ok`, `robots`, `blocked` or `error`, or null when no website was given), `sequence` and `usage` (tokens
and `est_cost_usd`). A website on your local suppression list is refused before anything is fetched.
A refused provider key is returned as a tool error.
