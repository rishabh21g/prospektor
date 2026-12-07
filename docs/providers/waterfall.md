---
title: The email waterfall
description: The order in which Prospektor checks, finds and verifies email addresses, when it stops, and what it caches and charges.
---

The crawl reads addresses from each business's own website, which costs nothing. For a lead it left
without a usable address, Prospektor can ask paid providers, cheapest first, and stop as soon as one
gives it an address it can use. Every address keeps the name of the source that gave it and of the
verifier that checked it.

## The order

On the server, `worker-enrich` runs these steps for each lead:

```text
  lead after the crawl
          |
          v
  1. MX check of the lead's addresses (free, DNS)
  2. verify the lead's addresses           (when the search asks for verification)
          |
          |  stop condition met? -- yes --> done
          v
  3. the organisation's own enrichers      Apollo, then Prospeo (its keys, its bill)
          |
          |  stop condition met? -- yes --> done
          v
  4. platform finders, in chain order      each answer goes through the verifiers
     finder 1 --> verify --> met? -- yes --> done
     finder 2 --> verify --> met? -- yes --> done
     ...
     pattern_guess (only when named)
```

The CLI and the MCP server run the same steps without step 3: they have no organisation and no
stored keys, only the keys in their environment. They spend no credits.

## The stop condition

A lead is satisfied when it has:

- an address the verifier answered `ok` for, when the search keeps only verified addresses
  (`--only-verified`, `only_verified`); otherwise
- any address whose domain is not known to refuse mail (its MX check did not fail).

## When finders are asked

A finder is asked about a lead only when all of these hold:

- the search asks for finding (`find_emails`; the CLI's `--find-emails` is on by default);
- a verifier key is set, because a found address is attached only after a verifier has answered
  for it;
- the lead is not already satisfied, and has no address from these finders yet;
- the lead has a domain, its crawl got as far as the site (`ok`, `blocked` or `robots`), the site
  is not suppressed, and the domain has an MX record;
- on the server, the deployment offers `email_finding` in `PROSPEKTOR_FEATURES`.

The CLI also needs the crawl on: `--no-crawl` turns finding off.

In the web app, the switches are under **More options** on a new search:

- **Find missing emails with paid finders** sets `find_emails`. It is shown when the deployment
  offers `email_finding`, with the credits each found address costs.
- **Also ask Apollo (or Prospeo) for emails, with your key** names that enricher in `sources`. It is
  shown once the organisation has set the enricher up under **Settings → Data sources**. Without a
  cap of the organisation's, the search sends one of two requests per business it asks for.

The estimate adds a `found_email` line when finding is on.

## The finder chain

`PROSPEKTOR_EMAIL_FINDERS` decides which finders are in the chain and in what order.

| Value | Chain |
| --- | --- |
| `auto` (default), unset or empty | Every finder whose key is set, cheapest first by declared price |
| A comma list, e.g. `icypeas,hunter,pattern_guess` | Those finders, in that order, if their keys are set |

`pattern_guess` is never part of `auto`. Name it to use it; it always runs last. An unknown name is
logged and skipped.

Each finder is asked once per domain per task. A provider's address is taken only when the
provider's own confidence is 0.7 or more, where it reports one (`MIN_CONFIDENCE` in
`prospektor/pipeline/finding.py`). Found addresses then go through the same personal-address and
suppression rules as crawled ones, and through the verifiers: an address is attached only when the
answer is `ok` or `catch_all`. A guess from `pattern_guess` is attached only on `ok`, and one is
enough.

When a provider refuses its key, it is left out for the rest of the run (CLI, MCP). On the server, a
refused key switches that finder off for every worker for a minute, and the chain carries on with the
next one.

## The verifier chain

`PROSPEKTOR_EMAIL_VERIFIERS` works the same way: `auto` (default) is every verifier with a key,
cheapest first; a comma list picks them and their order.

The first verifier answers. The next one is asked only after `unknown`, `catch_all` or an error.
`ok`, `invalid` and `disposable` are final. When every verifier leaves the question open, the
`catch_all` answer is kept over `unknown`. A verifier that refuses its key is skipped for the rest of
the chain's life. A failed lookup that is worth retrying is tried once more after a second.

The verifier that gave the final answer is stored as the address's `verified_by`. The MCP server
returns it with each email, and the CLI's CSV adds an `email_verified_by` column.

## Named people

Two finders return named people's addresses (`jane.smith@`) rather than shared inboxes: Findymail
and Prospeo. They are asked only for a search that keeps personal addresses:

| Surface | When named-people finders run |
| --- | --- |
| Hosted web app and API | The search sets `include_personal` (default: the organisation's setting) |
| CLI | Only with `--include-personal` |
| MCP server | Never: its searches keep no personal addresses |

Their answers are never written to the shared cache.

## Caching

| Cache | Where | Key | Kept | Holds |
| --- | --- | --- | --- | --- |
| Verification, server | Postgres `verification_cache` | SHA-256 of the address | 30 days | `ok`, `catch_all`, `invalid`, `disposable` from the platform's verifiers. `unknown` is asked again next time |
| Finder answers, server | Postgres `email_finder_cache` | Domain and provider | 30 days | Answers of Icypeas, Hunter and Anymail Finder on platform keys, including "nothing found" |
| Verification, local | `$PROSPEKTOR_HOME/verify.sqlite` | The address | 30 days | Every answer but `unknown` |
| Finder answers, local | Memory | Domain and provider | One run | Every answer |

`PROSPEKTOR_HOME` defaults to `~/.prospektor`. The server's caches are shared by every organisation,
which is why named-people finders and organisation-key providers never write to them.

## Provenance

Every email and phone on a lead records where it came from:

| Field | Meaning |
| --- | --- |
| `source` | `crawl`, or the provider that gave it (`hunter`, `apollo`, `overture`, ...) |
| `page` | For a crawled value, the page it was read on |
| `fetched_at` | When it was obtained |
| `kind` | `generic` (a shared inbox), `personal` or `other` |
| `mx` | Whether the domain accepts mail |
| `verification` | The verifier's answer |
| `key_owner` | `platform`, or `customer` for a value from the organisation's own key |

Exports and push targets flatten this into `email_source`, `phone_source`, `email_fetched` and
`phone_fetched`: the page a value was read on, else the source's name. See
[webhooks](../integrations/webhooks.md#the-payload).

## Credits

On the server, two metrics cover this page. Both default to 1 credit; set them to 0 on a deployment
that does not charge.

| Variable | Charged for |
| --- | --- |
| `PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL` | Each address the verifier answered, cached answers included. `unknown` and failed lookups are free |
| `PROSPEKTOR_CREDITS_PER_FOUND_EMAIL` | Each address a platform finder attached. Checking a found address is not charged again |

A search reserves credits up front and is settled with what it used. When the reservation runs out,
the remaining addresses are left unverified or unfound, and are not charged. Calls on an
organisation's own key (Apollo, Prospeo) cost no credits, though verifying what they return does.

## Settings

| Variable | Default | Service |
| --- | --- | --- |
| `PROSPEKTOR_EMAIL_FINDERS` | `auto` | `worker-enrich`, CLI, MCP |
| `PROSPEKTOR_EMAIL_VERIFIERS` | `auto` | `worker-enrich`, CLI, MCP |
| `PROSPEKTOR_FEATURES` | empty | `api`: add `verification` and `email_finding` to offer them |
| `PROSPEKTOR_VERIFY_CONCURRENCY`, `PROSPEKTOR_VERIFY_RATE_PER_S` | `10`, `50` | `worker-enrich` |
| `PROSPEKTOR_FIND_CONCURRENCY`, `PROSPEKTOR_FIND_RATE_PER_S` | `5`, `5` | `worker-enrich`, for a finder that declares no rate of its own |

The provider keys are listed on [Email finders](./email-finders.md) and [Verifiers](./verifiers.md).
