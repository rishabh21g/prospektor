---
title: Email finders
description: The email-finding providers Prospektor can ask, what each returns, its key and its price.
---

An email finder is asked for addresses at a domain when the crawl left a lead without one it can use.
Set a provider's key and it joins the chain; with `PROSPEKTOR_EMAIL_FINDERS=auto` (the default) the
chain runs cheapest first. The [waterfall](./waterfall.md) page explains when finders are asked, when
the chain stops, and what is cached.

Finding needs a verifier key as well: a found address is attached only once a verifier has answered
for it. See [Verifiers](./verifiers.md).

## At a glance

| Provider | Name | Key | USD per 1,000 lookups | Returns |
| --- | --- | --- | --- | --- |
| Anymail Finder | `anymailfinder` | `PROSPEKTOR_ANYMAILFINDER_API_KEY` | 8 | Shared inboxes |
| Icypeas | `icypeas` | `PROSPEKTOR_ICYPEAS_API_KEY` | 19 | Shared inboxes |
| Findymail | `findymail` | `PROSPEKTOR_FINDYMAIL_API_KEY` | 19.80 | Named people |
| Hunter | `hunter` | `PROSPEKTOR_HUNTER_API_KEY` | 24.50 | Shared inboxes |
| Prospeo | `prospeo` | `PROSPEKTOR_PROSPEO_API_KEY` | 49 | Named people |
| Pattern guess | `pattern_guess` | None | Free | Guessed shared inboxes |

Each key is also read without the `PROSPEKTOR_` prefix (`HUNTER_API_KEY`). The prices are the ones
the code declares, taken from each vendor's entry-level plan; they set the `auto` order and nothing
else. Your plan's real price may differ. To pick your own order, name the finders:

```sh
PROSPEKTOR_EMAIL_FINDERS=hunter,icypeas,pattern_guess
```

A finder that returns named people is asked only for a search that keeps personal addresses (see
[Named people](./waterfall.md#named-people)). Its answers never enter the shared cache.

## Anymail Finder

[anymailfinder.com](https://anymailfinder.com). Asks the company search for the shared inboxes it
knows at a domain. Only a `valid` answer is charged by Anymail Finder; "not found" is free. A search
can take up to three minutes, so this finder has a long timeout.

- Key: `PROSPEKTOR_ANYMAILFINDER_API_KEY`
- Price used for ordering: 8 USD per 1,000
- Named people: no

## Icypeas

[icypeas.com](https://www.icypeas.com). Runs a Domain Scan for the role addresses Icypeas knows at a
domain. A scan is started and then read back, so a lookup takes a few seconds. Only addresses Icypeas
rates `ultra_sure`, `very_sure` or `probable` are kept. Icypeas limits result reads to 30 a minute,
which paces this finder to well under one lookup a second.

- Key: `PROSPEKTOR_ICYPEAS_API_KEY`
- Price used for ordering: 19 USD per 1,000 (one credit when something is found)
- Named people: no

## Findymail

[findymail.com](https://www.findymail.com). Looks up the owner, founder or CEO at a domain and returns
their addresses. A miss is free.

- Key: `PROSPEKTOR_FINDYMAIL_API_KEY`
- Price used for ordering: 19.80 USD per 1,000
- Named people: yes

## Hunter

[hunter.io](https://hunter.io). Runs a Domain Search restricted to generic addresses, up to ten per
call. An address is kept only when Hunter's confidence score is 70 or more.

- Key: `PROSPEKTOR_HUNTER_API_KEY`
- Price used for ordering: 24.50 USD per 1,000
- Named people: no

## Prospeo

[prospeo.io](https://prospeo.io). Finds one owner-like person (owner, founder, CEO, managing director,
director, principal, partner or president) at the company's website, then reveals that person's
address. Only an address Prospeo marks as verified is kept. One lookup is two Prospeo credits.

- Key: `PROSPEKTOR_PROSPEO_API_KEY`
- Price used for ordering: 49 USD per 1,000
- Named people: yes

Prospeo runs two ways:

- **As a finder on an environment key.** The CLI and the MCP server use it whenever the key is set
  (the MCP server never asks it, as its searches keep no personal addresses). On the server it is on
  the default kill switch; take it off `PROSPEKTOR_SOURCES_DISABLED` to use a platform key.
- **As an organisation enricher on the organisation's own key.** An admin stores the key under
  **Settings → Data sources** or with `PUT /api/v2/sources/prospeo/credentials`. It then runs before the
  platform finders, for searches that name `prospeo` in `sources` and keep personal addresses, and
  costs no credits. This also needs Prospeo off the kill switch.

Prospeo's terms limit its results to the account holder's own use.

## Pattern guess

Not a provider: it guesses `info@`, `contact@`, `hello@` and `office@` at the lead's domain and asks
the verifier about each. A guess is attached only when the verifier answers `ok`, and at most one is
attached. A domain that accepts every address (`catch_all`) gets nothing.

- Key: none, but a verifier key is required
- Price: free, apart from the verifier lookups
- In `auto`: never. Name it in `PROSPEKTOR_EMAIL_FINDERS`; it always runs last

## Adding a finder

A finder implements the `EmailFinder` protocol in `prospektor/pipeline/finding.py` and is listed in
`prospektor/sources/finders.py`. See [Adding a provider](../contributing/adding-a-provider.md).
