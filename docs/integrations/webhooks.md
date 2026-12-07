---
title: Webhooks
description: Send each lead as a signed JSON POST to any https URL, for Zapier, n8n, Make or your own service, and verify the signature.
---

The webhook target posts one JSON object per lead to a URL you choose. Use it for Zapier, n8n, Make,
or a service of your own. It needs no OAuth app and is on by default; add `webhook` to
`PROSPEKTOR_SOURCES_DISABLED` to switch it off.

## Connect

In the dashboard, open **Integrations → Webhook**, paste the URL, and optionally a signing secret and
a header name. Leave **Send a test lead** on to check the receiver before saving.

Or through the API:

```sh
curl -X POST https://leads.example.com/api/v2/connections \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider": "webhook", "label": "CRM sync",
       "secret": {"webhook_url": "https://hooks.example.com/prospektor", "auth_token": "a-long-random-secret"},
       "send_test": true}'
```

| `secret` field | Required | Meaning |
| --- | --- | --- |
| `webhook_url` | Yes | Where leads are posted |
| `auth_token` | No | The signing secret. With it, every request is signed (see [Signatures](#signatures)) |
| `auth_header` | No | A header name. With it, the token is also sent as that header's value, for a receiver that checks a static header. Needs `auth_token` |

The rules for each field:

- The URL is `https://` on port 443, at most 2,048 characters, with no user name or password.
- Its host must not resolve to a private, loopback or link-local address. The address is checked
  again on every request, and the request goes to the address that was checked.
- Redirects are never followed.
- The header name is ASCII letters, digits and hyphens, at most 64 characters. It cannot be a
  header Prospektor sets itself (`Content-Type`, `Idempotency-Key`, `X-Prospektor-Signature`,
  `X-Prospektor-Timestamp`, `Host`, `Cookie` and the like).
- The token is at most 1,024 printable characters, and ASCII when a header name is given.

`"send_test": true` posts a sample lead with `"test": true` and the name "Prospektor test row (safe
to delete)". Nothing else is posted until you push.

## The payload

Each request is one flat JSON object with the schema `prospektor.lead.v1`. With the `row_per_email`
contact policy, a lead with several usable emails is sent once per email (up to five), each with that
email as `email`.

- Empty values are left out. A receiver must not expect every key.
- Keys are only ever added to this schema, never renamed or removed. A breaking change would get a
  new `schema` value.
- Lists (`phones`, `emails`, `socials`, `icp_reasons`) are strings joined with `; `.

| Key | Meaning |
| --- | --- |
| `schema` | Always `prospektor.lead.v1` |
| `id` | The place's stable ID, the same in every search. Dedupe or upsert on it |
| `lead_id`, `search_id` | The lead and the search it came from |
| `url` | The lead's page in the dashboard |
| `name`, `category`, `website`, `domain` | The business |
| `address` | The address on one line |
| `street`, `locality`, `region`, `postcode`, `country` | The address in parts. `country` is ISO 3166-1 alpha-2 |
| `lat`, `lng` | Coordinates |
| `phone`, `phones` | The primary phone, and every phone |
| `email`, `emails` | The primary email (or this row's own), and every email |
| `email_kind` | `generic`, `personal` or `other` |
| `email_verification` | The verifier's answer: `ok`, `catch_all`, `invalid`, `disposable`, `unknown` |
| `email_mx` | `true` when the email's domain accepts mail, `false` when it does not |
| `email_source`, `phone_source` | The page the value was read on, or the source that gave it (`overture`, `hunter`, ...) |
| `email_fetched`, `phone_fetched` | When each value was obtained (ISO date) |
| `socials` | Social profile URLs |
| `source`, `confidence`, `crawl_status` | The place record's source, its confidence (0 to 1), and how the site crawl went |
| `icp_score`, `icp_reasons`, `outreach_angle`, `outreach_opener` | Scoring and the drafted opener, when the search asked for them |
| `synced_at` | When this push ran |

The test lead also carries `"test": true`. You can rename, drop or add keys in the connection's
[field mapping](./index.md#field-mapping); the defaults are the table above.

An example (sent as compact JSON, shown indented here):

```json
{
  "schema": "prospektor.lead.v1",
  "id": "c1ababa5ea14a5446488024b354ac174",
  "lead_id": "lead_01KBX3Q9N4ZJ6W8T2M5R7Y0C1D",
  "search_id": "srch_01KBX3PZ8F4G6H2J9K3M5N7Q8R",
  "url": "https://leads.example.com/app/leads/lead_01KBX3Q9N4ZJ6W8T2M5R7Y0C1D",
  "name": "Harbour Dental",
  "category": "dentist",
  "website": "https://harbourdental.example.com/",
  "domain": "harbourdental.example.com",
  "address": "12 Quay St, Sydney, NSW, 2000, AU",
  "street": "12 Quay St",
  "locality": "Sydney",
  "region": "NSW",
  "postcode": "2000",
  "country": "AU",
  "lat": -33.8611,
  "lng": 151.2101,
  "phone": "+61290000000",
  "phones": "+61290000000",
  "email": "info@harbourdental.example.com",
  "emails": "info@harbourdental.example.com",
  "email_kind": "generic",
  "email_verification": "ok",
  "email_mx": true,
  "email_source": "https://harbourdental.example.com/contact",
  "phone_source": "overture",
  "email_fetched": "2026-12-02",
  "phone_fetched": "2026-12-01",
  "socials": "https://www.facebook.com/harbourdental",
  "source": "overture",
  "confidence": 0.93,
  "crawl_status": "ok",
  "icp_score": 82,
  "icp_reasons": "Independent practice; Books online",
  "synced_at": "2026-12-07T10:00:00+00:00"
}
```

## Headers

| Header | When | Value |
| --- | --- | --- |
| `Content-Type` | Always | `application/json` |
| `User-Agent` | Always | `Prospektor-Webhook/1` |
| `Idempotency-Key` | Always | The first 40 hex characters of SHA-256 of the payload without `synced_at` |
| `X-Prospektor-Timestamp` | With a signing secret | Unix time in seconds when the request was signed |
| `X-Prospektor-Signature` | With a signing secret | `sha256=` followed by the hex HMAC-SHA256 of `<timestamp>.<raw body>`, keyed with the secret |
| Your `auth_header` | With a header name | The token |

`Idempotency-Key` leaves out `synced_at` so it stays the same on every retry of one lead, even when
the run rebuilds the body. Keep the keys you have seen for a day and drop a repeat, or upsert on `id`.

## Delivery and retries

- One POST per lead, 5 a second by default. Set `rate_per_second` on the connection to change it
  (at most 10). Each request times out after 30 seconds.
- Any `2xx` means delivered. Answer quickly and do slow work after responding.
- A `5xx`, a `408`, a `429` or a connection that failed is tried twice more, after 1 s and then 4 s.
  A `429` waits for its `Retry-After` instead, up to 30 s. After that the lead goes back to the run,
  which tries again up to five times (waiting 5 s, 20 s, 60 s, 180 s, 600 s), with the same
  `Idempotency-Key`. A `429` also slows the rest of the run.
- `401`, `403`, `404`, `410`, or any redirect, marks the connection **expired**: the run pauses until
  the URL is pasted again.
- Any other `4xx` fails that lead only. The run goes on.
- A lead whose JSON is over 256 KB is not sent.
- A lead whose mapped values have not changed since its last push to this connection is skipped.

So, to reject one request without breaking the connection, answer `400` or `422`, not `401`.

## Signatures

Set a signing secret (`auth_token`) and every request carries `X-Prospektor-Timestamp` and
`X-Prospektor-Signature`. To check one:

1. Read the raw request body as bytes, before any JSON parsing.
2. Compute HMAC-SHA256 with the secret over the timestamp header, a `.`, and the raw body.
3. Compare `sha256=<hex>` with the signature header in constant time.
4. Reject a timestamp more than five minutes from your clock.

### Python

```python
import hashlib
import hmac
import os
import time

from flask import Flask, abort, request

SECRET = os.environ["PROSPEKTOR_WEBHOOK_SECRET"].encode()
MAX_AGE_S = 300

app = Flask(__name__)


def verified(body: bytes, timestamp: str, signature: str) -> bool:
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > MAX_AGE_S:
        return False
    digest = hmac.new(SECRET, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", signature)


@app.post("/prospektor")
def receive():
    body = request.get_data()  # the raw bytes
    if not verified(body, request.headers.get("X-Prospektor-Timestamp", ""),
                    request.headers.get("X-Prospektor-Signature", "")):
        abort(400)  # not 401: that would mark the connection expired
    lead = request.get_json()
    # dedupe on request.headers["Idempotency-Key"] or lead["id"], then store the lead
    return "", 204
```

### Node

```js
import crypto from "node:crypto";
import express from "express";

const SECRET = process.env.PROSPEKTOR_WEBHOOK_SECRET;
const MAX_AGE_S = 300;
const app = express();

function verified(body, timestamp, signature) {
  if (!/^\d+$/.test(timestamp) || Math.abs(Date.now() / 1000 - Number(timestamp)) > MAX_AGE_S) {
    return false;
  }
  const digest = crypto.createHmac("sha256", SECRET).update(`${timestamp}.`).update(body).digest("hex");
  const expected = Buffer.from(`sha256=${digest}`);
  const given = Buffer.from(signature);
  return expected.length === given.length && crypto.timingSafeEqual(expected, given);
}

// express.raw keeps the body as a Buffer: the signature is over these exact bytes.
app.post("/prospektor", express.raw({ type: "application/json" }), (req, res) => {
  const ok = verified(req.body, req.get("X-Prospektor-Timestamp") ?? "", req.get("X-Prospektor-Signature") ?? "");
  if (!ok) return res.status(400).end(); // not 401: that would mark the connection expired
  const lead = JSON.parse(req.body);
  // dedupe on req.get("Idempotency-Key") or lead.id, then store the lead
  res.status(204).end();
});

app.listen(3000);
```

## Recipes

### Zapier

1. Create a Zap with the trigger **Webhooks by Zapier → Catch Hook** and copy the webhook URL Zapier
   shows.
2. In Prospektor, connect a webhook with that URL and send the test lead.
3. Back in Zapier, test the trigger: it picks up the test lead and its keys. Add your actions.

Zapier's hook URL is the secret: anyone with it can post to your Zap. Keep it private.

### n8n

1. Add a **Webhook** node. Set the HTTP method to `POST`, and **Authentication** to **Header Auth**
   with a credential whose name is, for example, `X-Prospektor-Token` and whose value is a long random
   string.
2. Activate the workflow and copy the node's **production** URL. The test URL only listens while the
   editor is waiting.
3. In Prospektor, connect a webhook with that URL, `auth_header` set to `X-Prospektor-Token` and
   `auth_token` set to the same value. The token then also signs each request, if you want to check
   the signature in a later node.

### Make

1. Add a **Webhooks → Custom webhook** module, create a webhook, and copy its address.
2. In Prospektor, connect a webhook with that address and send the test lead.
3. In Make, let the module determine the data structure from the test lead, then add your modules.
