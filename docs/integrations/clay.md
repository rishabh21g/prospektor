---
title: Clay
description: Send leads to a Clay table through its webhook, one row per lead, within the table's submission cap.
---

The Clay integration posts each lead as one JSON row to a Clay table's webhook. Clay then runs its
own enrichments on the rows. It needs no OAuth app and is on by default; add `clay` to
`PROSPEKTOR_SOURCES_DISABLED` to switch it off.

## Connect a table

1. In [Clay](https://www.clay.com), add a webhook source to a table and copy its URL. If you set an
   auth token on the webhook, copy the header name and token too.
2. In Prospektor, open **Integrations → Clay**, paste the URL (and the header and token, if any), and
   leave **Send a test row** on. The test row is named "Prospektor test row (safe to delete)".

Or through the API:

```sh
curl -X POST https://leads.example.com/api/v2/connections \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider": "clay", "label": "Dentists table",
       "secret": {"webhook_url": "<webhook URL from Clay>"},
       "send_test": true}'
```

The URL must be `https://` on port 443, on `clay.com` or one of its subdomains, with no user name or
password. Its host must not lead to a private address, and redirects are not followed. The header
name and token go together or not at all.

One connection is one table. Pasting a new URL moves the connection to the new table and starts a new
count.

## What is sent

One row per lead (`company_only`, the default), or one row per usable email, up to five
(`row_per_email`). Rows are posted at 5 a second by default; set `rate_per_second` on the connection
to change it (at most 10).

| Column | From |
| --- | --- |
| `prospektor_id` | The lead's stable ID |
| `company_name`, `domain`, `website`, `category` | The business |
| `email`, `email_kind`, `email_verification` | The primary email (or the row's own) |
| `all_emails`, `all_phones`, `socials` | Lists, joined with `; ` |
| `phone` | The primary phone, E.164 |
| `address`, `city`, `state`, `postcode`, `country`, `lat`, `lng` | The address |
| `email_source`, `phone_source`, `data_date` | Provenance, and the date the email was obtained |
| `source`, `confidence`, `crawl_status` | The place record |
| `score`, `score_reasons`, `outreach_angle`, `opener` | Scoring and the drafted opener, when the search asked for them |
| `prospektor_url`, `prospektor_search_id`, `synced_at` | Links back to Prospektor |

Empty values are left out. You can rename, drop or add columns in the connection's
[field mapping](./index.md#field-mapping).

## Append only

A Clay webhook only appends rows, so a lead is sent to a connection **once**. A later push of the
same lead skips it, unless the push sets `"resend": true`, which sends again the leads that changed
since they were sent.

A row that left Prospektor but got no answer may or may not have arrived. It is reported `unknown`
and is not sent again, so the table never gets a duplicate. A row that never left (the connection
failed) is retried.

## Limits

| Limit | Value | What happens |
| --- | --- | --- |
| Rows per webhook | 50,000 | Prospektor counts every row it sends, the test row included. A push that selects more leads than the webhook has left is refused before it starts, with the number remaining. When Clay itself says the webhook is full, the run stops: connect a new webhook |
| Row size | 64 KB | A larger row is not sent and fails on its own. Shorten a mapped field |
| Rate | 5 a second (up to 10) | A `429` waits for `Retry-After`, or 10 s, and slows the rest of the run |

If your Clay plan deletes rows automatically so the webhook has no cap, set `auto_delete` on the
connection and Prospektor stops counting.

## Errors

| Clay answers | Effect |
| --- | --- |
| `2xx` | The row is sent |
| `401`, `403`, `404`, `410`, or a redirect | The connection is marked expired. Paste a new URL |
| `408`, `5xx` | The batch is retried, up to five tries. After that its rows are reported `unknown`, since Clay may hold them |
| Another `4xx` | That row fails; the others go on |
