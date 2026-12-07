---
title: Apollo
description: Push leads to Apollo as accounts and contacts, connect with OAuth or a pasted key, and use the same connection to enrich leads.
---

The Apollo integration creates an Apollo account for each lead and a contact for its email,
attached to that account. The same connection can also run the other way: as an enricher that asks
Apollo for a lead's company details, and for one named person there, using the organisation's own
Apollo credits.

## Set up the app (operators)

1. Register an OAuth app with [Apollo](https://www.apollo.io) and add the redirect URL:

   ```text
   https://leads.example.com/api/v2/integrations/apollo/oauth/callback
   ```

2. Set its credentials on `api` and `worker-enrich`:

   ```sh
   PROSPEKTOR_APOLLO_CLIENT_ID=...
   PROSPEKTOR_APOLLO_CLIENT_SECRET=...
   ```

3. If the scopes your app was approved for differ from the defaults, list them. The value replaces
   the default list, space- or comma-separated:

   ```sh
   PROSPEKTOR_APOLLO_SCOPES="account_bulk_create contacts_bulk_create"
   ```

Without both credentials Apollo is not offered. To switch it off while keeping the app, add `apollo`
to `PROSPEKTOR_SOURCES_DISABLED`.

### Pasted API keys

By default an organisation connects through OAuth only. To also let it paste an Apollo API key:

```sh
PROSPEKTOR_APOLLO_AUTH_MODES=oauth,api_key
```

Apollo's terms restrict giving a third party access to its API and do not say whether this use is
allowed, so the admin who pastes a key must first accept a statement that their agreement with Apollo
permits it. The OAuth app's credentials are still required in this mode.

## Connect an account

In the dashboard, open **Integrations → Apollo** and approve access, or paste a key when that mode is
on. The connection is bound to the Apollo team that approved it. Apollo has no revoke endpoint: to
cut access entirely, also remove the app in Apollo's settings.

Tell Prospektor which Apollo plan the account is on, so pushes stay inside its request limits. Set it
in the connection's settings, or with
`PATCH /api/v2/connections/{id}` and `{"settings": {"plan": "basic"}}`:

| Plan | Requests per minute, hour, day |
| --- | --- |
| `free` (default) | 50, 200, 600 |
| `basic`, `professional` | 200, 400, 2,000 |
| `organization` | 200, 600, 6,000 |

A push uses only `PROSPEKTOR_SYNC_RATE_HEADROOM` (default 80%) of each window. When a window is full
for up to two minutes, the push waits; for longer, the run pauses and resumes when the window
reopens.

## What a push writes

- **Accounts**, one per lead, matched by Apollo on name and domain.
- **Contacts**, one for the lead's best email by default (`role_contact`), attached to the account as
  they are created.
- Every record gets the label `Prospektor`.
- Writes go in batches of 100.

Apollo's bulk endpoints **create and never update**. A record Apollo already holds comes back as
existing and is reported `unchanged` with the code `matched_existing`: its fields in Apollo are left
as they are, and the result links to it.

### Mapping

| Lead field | Account field | Written |
| --- | --- | --- |
| `name`, `domain` | `name`, `domain` | Always (Apollo matches on these) |
| `primary_phone` (E.164) | `phone` | First push |
| `full_address` | `raw_address` | First push |
| `socials` | `linkedin_url`, `facebook_url`, `twitter_url` | First push |

| Lead field | Contact field | Written |
| --- | --- | --- |
| `email` (lower-cased) | `email` | Always |
| `name` | `organization_name` | First push |
| `primary_phone`, `full_address` | `phone`, `present_raw_address` | First push |

Prospektor's own values (Prospektor ID, category, score, primary email, source, lead URL, and on
contacts the email kind, verification, opener and angle) map to Apollo custom fields. Those fields
must exist in Apollo first, so these mapping rows start switched off: create the custom fields in
Apollo, then switch the rows on in the connection's mapping.

## Apollo as an enricher

With the `apollo` source linked to a connection, Prospektor can ask Apollo about leads during a
search. It runs after the free steps and before the platform's email finders (see the
[waterfall](../providers/waterfall.md#the-order)), only while a lead has no usable address.

For each lead with a domain:

1. **Company enrichment** (1 Apollo credit): phone, and company details such as employee count,
   industry, founding year, revenue, LinkedIn page and up to 25 technologies. An answer for a
   different registered domain is ignored.
2. **One named person** (1 Apollo credit, only for a search that keeps personal addresses): a free
   people search for an owner, founder, C-level or partner with an address, then a match to reveal
   it.

The calls use the organisation's Apollo credits and cost no Prospektor credits. What Apollo returns
is stored for that organisation only, as Apollo's terms require.

To turn it on:

1. Add the enrichment scopes to the app and to `PROSPEKTOR_APOLLO_SCOPES`, beside the push scopes:
   `organizations_enrich`, `mixed_people_api_search`, `people_match`. A pasted key must be a master
   key for the people search.
2. Connect Apollo under **Integrations**.
3. Link the source to that connection and turn it on. In the dashboard, an admin opens
   **Settings → Data sources** and presses **Use my Apollo connection** on the Apollo row: with one
   working Apollo connection that links it and turns it on; with several, a dialog asks which one.
   Without a connection the row links to **Integrations** instead. Or call the API:

   ```sh
   curl -X PATCH https://leads.example.com/api/v2/sources/apollo \
     -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
     -H "Content-Type: application/json" \
     -d '{"connection_id": "conn_...", "enabled": true, "settings": {"max_calls_per_search": 500}}'
   ```

4. Name it in a search: `"sources": ["apollo"]`. A cap must apply, from the source's settings or the
   search's `source_budgets.apollo`.

Removing the source's link (**Remove** on the Apollo row, or
`DELETE /api/v2/sources/apollo/credentials`) turns it off without disconnecting the push connection.
