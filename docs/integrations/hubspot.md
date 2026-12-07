---
title: HubSpot
description: Set up the HubSpot OAuth app, push leads as companies and contacts, and receive unsubscribes and deletions back.
---

The HubSpot integration writes each lead as a HubSpot company, with a contact for its email address
linked to that company. It also listens to HubSpot: when a contact unsubscribes, asks for a privacy
deletion, or is merged, Prospektor updates its own records so that address is not sent again.

HubSpot connects with OAuth only. On a self-hosted deployment, the operator registers one HubSpot app;
each organisation then connects its own HubSpot account through it.

## Set up the app (operators)

1. In a [HubSpot](https://www.hubspot.com) developer account, create an app with OAuth.
2. Add the redirect URL, with your public origin:

   ```text
   https://leads.example.com/api/v2/integrations/hubspot/oauth/callback
   ```

3. Request these scopes:

   | Scope | Why |
   | --- | --- |
   | `crm.objects.companies.read`, `crm.objects.companies.write` | Read and upsert companies |
   | `crm.objects.contacts.read`, `crm.objects.contacts.write` | Read and upsert contacts |
   | `crm.schemas.companies.write`, `crm.schemas.contacts.write` | Create Prospektor's custom properties |
   | `communication_preferences.read` (optional) | The daily unsubscribe check. Without it, that check is skipped |

4. Under webhooks, set the target URL and subscribe to `contact.privacyDeletion`, `contact.deletion`,
   `contact.merge`, `company.deletion` and `company.merge`:

   ```text
   https://leads.example.com/api/v2/webhooks/hubspot
   ```

5. Set the app's credentials on `api` and `worker-enrich`, then restart them:

   ```sh
   PROSPEKTOR_HUBSPOT_CLIENT_ID=...
   PROSPEKTOR_HUBSPOT_CLIENT_SECRET=...
   ```

Without both variables HubSpot is not offered. To switch it off while keeping the app, add `hubspot`
to `PROSPEKTOR_SOURCES_DISABLED`.

## Connect an account

In the dashboard, open **Integrations → HubSpot** and approve access in HubSpot. An organisation
admin does this once. The connection is bound to the HubSpot account (hub) that approved it.
Disconnecting revokes the refresh token at HubSpot.

## What a push writes

- **Companies** are upserted on `prospektor_id`, a unique custom property Prospektor creates. Pushing
  the same lead again updates the same company.
- **Contacts** are upserted on `email`, one for the lead's best email by default (`role_contact`), or
  one per usable email with `all_emails`. See [contact policies](./index.md#contact-policies).
- Each contact is associated with its company.
- Writes go in batches of 100. A batch with one bad record is split until the record is found, and
  only that record fails.

The first push creates Prospektor's properties in a **Prospektor** property group on companies and
contacts. HubSpot allows ten unique properties on companies; if they are all taken, the push stops
and says so.

### Mapping

HubSpot's own properties are written on the **first push only**, so an edit made in HubSpot is kept.
Prospektor's own `prospektor_*` properties are updated on every push.

| Lead field | Company property | Written |
| --- | --- | --- |
| `name`, `domain`, `website` | `name`, `domain`, `website` | First push |
| `primary_phone` (E.164) | `phone` | First push |
| `address`, `locality`, `region`, `postcode`, `country` | `address`, `city`, `state`, `zip`, `country` | First push |
| `prospektor_id` | `prospektor_id` | Always |
| `category`, `primary_email`, `emails`, `phones`, `socials` | `prospektor_category`, `prospektor_primary_email`, `prospektor_emails`, `prospektor_phones`, `prospektor_socials` | Always |
| `email_kind`, `email_verification` | `prospektor_email_kind`, `prospektor_email_verification` | Always |
| `email_source`, `phone_source`, `email_fetched` | `prospektor_email_source`, `prospektor_phone_source`, `prospektor_data_date` | Always |
| `source`, `confidence`, `crawl_status` | `prospektor_source`, `prospektor_confidence`, `prospektor_crawl_status` | Always |
| `icp_score`, `icp_reasons`, `outreach_angle`, `outreach_opener` | `prospektor_score`, `prospektor_score_reasons`, `prospektor_outreach_angle`, `prospektor_opener` | Always |
| `lat`, `lng`, `lead_url`, `search_id`, `synced_at` | `prospektor_lat`, `prospektor_lng`, `prospektor_lead_url`, `prospektor_search_id`, `prospektor_synced_at` | Always |

| Lead field | Contact property | Written |
| --- | --- | --- |
| `email` (lower-cased) | `email` | Always |
| `name` | `company` | First push |
| `primary_phone`, `website`, `locality`, `region`, `postcode`, `country` | `phone`, `website`, `city`, `state`, `zip`, `country` | First push |
| `prospektor_id`, `email_kind`, `email_verification`, `email_source` | `prospektor_id`, `prospektor_email_kind`, `prospektor_email_verification`, `prospektor_email_source` | Always |
| `icp_score`, `outreach_opener`, `outreach_angle`, `lead_url` | `prospektor_score`, `prospektor_opener`, `prospektor_outreach_angle`, `prospektor_lead_url` | Always |

A contact that already existed in HubSpot and was not created by Prospektor gets only the
`prospektor_*` properties: its own fields are left alone. You can change the mapping per connection;
see [field mapping](./index.md#field-mapping).

### Rate limit

HubSpot allows about 110 requests per 10 seconds for an app. That limit is rolling, so Prospektor
leaves it to HubSpot's `429`: the push waits, slows down and carries on.

## Inbound webhook

HubSpot posts events to `<origin>/api/v2/webhooks/hubspot`. Prospektor checks HubSpot's v3 signature
(rejecting a timestamp more than five minutes old), or the v1 signature when v3 is absent, using the
app's client secret. A request that fails the check gets `401`. Events older than 24 hours are
ignored, and each event is applied once.

| Event | Effect in Prospektor |
| --- | --- |
| `contact.privacyDeletion` | The address is added to the organisation's suppression list, and the link to the HubSpot record is cleared |
| `contact.deletion`, `company.deletion` | The record is marked deleted in HubSpot. Nothing is suppressed |
| `contact.merge`, `company.merge` | The link follows the record it was merged into |

Only records Prospektor wrote are affected. The events are applied on `worker-enrich`
(`sync.webhook`).

## Daily unsubscribe check

Once a day, for each HubSpot connection that granted `communication_preferences.read`, Prospektor asks
HubSpot about every contact it wrote in the last 180 days. A contact that has unsubscribed from any
email subscription is added to the organisation's suppression list. The check uses at most 80% of
HubSpot's request limit and runs on `worker-enrich` (`sync.pull`).
