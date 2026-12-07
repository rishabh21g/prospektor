---
title: Integrations
description: Send leads from Prospektor to HubSpot, Apollo, Clay or any webhook, and how connections, pushes and field mappings work.
---

An integration sends leads from Prospektor into a tool you already use. You connect the tool once,
then push a search, a list or a hand-picked set of leads to it. Pushes run in the background on the
server; the CLI and the MCP server have no integrations, they write files instead.

## Targets

| Target | Connect with | Sends | Also |
| --- | --- | --- | --- |
| [HubSpot](./hubspot.md) | OAuth | Companies, and contacts linked to them | Unsubscribes and privacy deletions come back as suppressions |
| [Apollo](./apollo.md) | OAuth, or a pasted API key | Accounts, and contacts attached to them | The same connection can enrich leads from Apollo |
| [Clay](./clay.md) | A Clay table's webhook URL | One row per lead | |
| [Webhook](./webhooks.md) | Any https URL | One signed JSON object per lead | Zapier, n8n, Make, or your own service |

HubSpot and Apollo are offered only when the operator has registered an OAuth app and set its client
ID and secret. Clay and the webhook need nothing from the operator and are on by default.

## Connecting

In the dashboard, open **Integrations** and pick a target. OAuth targets send you to the vendor to
approve access, then back to the dashboard. Clay and webhooks take a pasted URL, and can post a test
row before the connection is saved.

Through the API, an OAuth connection starts at `GET /api/v2/integrations/{provider}/oauth/start` and
the vendor returns to `<origin>/api/v2/integrations/{provider}/oauth/callback`. A pasted credential is
`POST /api/v2/connections`:

```sh
curl -X POST https://leads.example.com/api/v2/connections \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider": "webhook", "label": "Zapier", "secret": {"webhook_url": "https://hooks.example.com/abc"}, "send_test": true}'
```

Only organisation admins can connect, change or remove a connection. Every credential is encrypted at
rest with the credentials key ring (`PROSPEKTOR_CREDENTIALS_KEYS`) and is never returned by the API.
The [API reference](../api/overview.md#reference) has every connection, mapping and sync-run route.

## Pushing

Choose the leads, preview what will be sent, then push:

```sh
curl -X POST https://leads.example.com/api/v2/connections/$CONNECTION_ID/pushes \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"selection": {"search_id": "srch_..."}, "options": {"contact_policy": "company_only"}}'
```

A selection names leads in exactly one way: `ids`, `search_id`, `list_id`, or a `filter` (with
optional `exclude_ids`). `POST /api/v2/connections/{id}/pushes/preview` shows the first few payloads
and how many leads will be skipped. The push returns `202` at once with a sync run; follow it with
`GET /api/v2/sync-runs/{id}` and its `/items`.

What a push does:

- Suppressed leads and addresses are skipped.
- A lead whose mapped values have not changed since its last push to that connection is skipped.
- Each lead becomes a company (or a row), plus contacts as the contact policy says.
- A run ends `succeeded`, `partial` or `failed`. A failed batch is retried up to five times, waiting
  5 s, 20 s, 60 s, 180 s, then 600 s. `POST /api/v2/sync-runs/{id}/retry` starts a new run with the leads
  behind the failed items; `/cancel` stops a run before its next batch.
- When the vendor rejects the credential, the connection is marked expired and its runs pause.
  Reconnecting resumes them from the batch they stopped at.

### Contact policies

| Policy | Sends | Targets |
| --- | --- | --- |
| `role_contact` (default for CRMs) | The company and one contact for its best email | HubSpot, Apollo |
| `all_emails` | The company and a contact for each usable email, up to 5 | HubSpot, Apollo |
| `company_only` | The company alone | All. The default for Clay and webhooks |
| `row_per_email` | One row per usable email, up to 5 | Clay, webhooks |

The best email is chosen in this order: verified `ok`, then `catch_all`; a person's address over a
shared inbox; one seen on the business's own site over one from a provider. `invalid` and
`disposable` addresses never become contacts.

## Field mapping

Each connection has a mapping from Prospektor's lead fields to the target's fields, seeded with
defaults when it is created. Edit it in the dashboard or with
`GET`/`PUT /api/v2/connections/{id}/mappings`; `POST .../mappings/reset` restores the defaults and
`GET /api/v2/connections/{id}/fields` lists the target's fields.

- A value that is empty is left out: a push never blanks a field in the target.
- Lists (phones, emails, socials) are joined with `; `.
- Transforms: `none`, `first`, `lowercase`, `join_semicolon`, `e164` (phones), `bool_yes_no`,
  `iso_date`, `epoch_ms`, `truncate:<n>` and `social:<linkedin|facebook|x>`.
- Some fields are written on the first push only, so a correction made in the CRM stays. The field
  that identifies the record is always sent.

The lead fields you can map: `prospektor_id`, `lead_id`, `search_id`, `lead_url`, `name`, `category`,
`website`, `domain`, `address`, `locality`, `postcode`, `region`, `country`, `full_address`, `lat`,
`lng`, `primary_phone`, `phones`, `primary_email`, `emails`, `email`, `email_kind`,
`email_verification`, `email_mx`, `email_source`, `phone_source`, `email_fetched`, `phone_fetched`,
`socials`, `source`, `confidence`, `crawl_status`, `icp_score`, `icp_reasons`, `outreach_angle`,
`outreach_opener`, `synced_at`.

## Where pushes run

Pushes, inbound webhooks and the daily HubSpot poll run on `worker-enrich`, on the `sync` queue
(`sync.plan`, `sync.run_batch`, `sync.webhook`, `sync.pull`). The `api` service only accepts the
request and queues it.

Requests to a vendor are paced. For limits counted in fixed windows (Apollo's per minute, hour and
day; Clay's and webhooks' per second), every worker shares one counter per vendor account in Redis,
and a push uses only a share of the limit:

```sh
PROSPEKTOR_SYNC_RATE_HEADROOM=0.8   # 0 < value <= 1; the default leaves 20% for your own use
```

A vendor's own `429` slows the rest of the run: each one halves its pace.

## Settings

| Variable | Service | Meaning |
| --- | --- | --- |
| `PROSPEKTOR_HUBSPOT_CLIENT_ID`, `PROSPEKTOR_HUBSPOT_CLIENT_SECRET` | `api`, `worker-enrich` | Offer HubSpot |
| `PROSPEKTOR_APOLLO_CLIENT_ID`, `PROSPEKTOR_APOLLO_CLIENT_SECRET` | `api`, `worker-enrich` | Offer Apollo |
| `PROSPEKTOR_APOLLO_AUTH_MODES` | `api`, `worker-enrich` | `oauth` (default) or `oauth,api_key` |
| `PROSPEKTOR_APOLLO_SCOPES` | `api`, `worker-enrich` | The scopes your Apollo app holds |
| `PROSPEKTOR_SYNC_RATE_HEADROOM` | `worker-enrich` | Share of a vendor's limit a push may use. Default `0.8` |
| `PROSPEKTOR_SYNC_CONCURRENCY` | `worker-enrich` | Sync tasks in flight per process. Default `2` |
| `PROSPEKTOR_SOURCES_DISABLED` | every service | Add `hubspot`, `apollo`, `clay` or `webhook` to switch a target off |

`PROSPEKTOR_SOURCES_DISABLED` replaces its default (`foursquare_api,prospeo`) when set, so keep those
names in it:

```sh
PROSPEKTOR_SOURCES_DISABLED=foursquare_api,prospeo,clay
```
