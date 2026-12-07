---
title: Providers and keys
description: Which outside services Prospektor can call, how it reads their keys, and how to switch one off.
---

Prospektor finds businesses with open data and needs no paid service to run. Every paid provider is
optional and runs on a key you bring: your own account, your own bill. This page lists the providers,
how keys are read, and which key wins when there are two.

## Provider families

| Family | What it does | Page |
| --- | --- | --- |
| Discovery sources | Find the businesses in a region: Overture Maps (default), Foursquare OS Places, AllThePlaces, Google Places | [Discovery sources](./discovery-sources.md) |
| Website search | Look up a website for a business that has none, so it can be crawled | [Discovery sources](./discovery-sources.md#website-search) |
| Email finders | Ask a provider for addresses at a domain the crawl left without one | [Email finders](./email-finders.md) |
| Email verifiers | Check whether a mailbox exists | [Verifiers](./verifiers.md) |
| AI model | Score leads against your ideal customer and draft openers | [AI](../ai/index.md) |

Finders and verifiers run as a chain, cheapest first. The [waterfall](./waterfall.md) page explains the
order, when it stops, and what is cached.

## How keys are read

### Environment variables

The CLI, the MCP server and a self-hosted deployment read keys from the environment. A key is
`PROSPEKTOR_<NAME>_API_KEY`; the same name without the prefix is accepted as a fallback, and the
prefixed one wins when both are set. An empty value counts as unset.

```sh
export PROSPEKTOR_HUNTER_API_KEY=...        # preferred
export MILLIONVERIFIER_API_KEY=...          # also read
uv run prospektor search dentist --region "Sydney NSW" --verify
```

On a self-hosted deployment, set the finder and verifier keys on `worker-enrich`, which makes those
calls. [Configuration](../self-hosting/configuration.md) lists which service reads which variable.

### Keys an organisation stores (hosted web app)

On the hosted web app, or any server deployment, an organisation can store its own key for a source
that takes one. Open **Settings → Data sources** in the dashboard, or call the API:

```sh
curl -X PUT https://leads.example.com/api/v2/sources/google_places/credentials \
  -H "Authorization: Bearer $PROSPEKTOR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"credentials": {"api_key": "..."}}'
```

The API tests the key with the provider first, then seals it with the credentials key ring
(`PROSPEKTOR_CREDENTIALS_KEYS`) and turns the source on. The key is never returned; the dashboard
shows its last four characters. `DELETE /api/v2/sources/{name}/credentials` removes it and turns the
source off. Only an organisation admin can store or delete a key.

The sources that take an organisation's key:

| Source | How the key is given | Before it can run |
| --- | --- | --- |
| `google_places` | `PUT /api/v2/sources/google_places/credentials` | An owner accepts its terms statement |
| `prospeo` | `PUT /api/v2/sources/prospeo/credentials` | The operator takes it off the kill switch |
| `apollo` | The organisation's Apollo connection under **Integrations** | Connected, then linked with **Use my Apollo connection** under **Settings → Data sources**, or `PATCH /api/v2/sources/apollo` with its `connection_id` |

A source on an organisation's key runs only when a search names it in `sources` and a cap is set,
either on the organisation (`max_calls_per_search`, `max_usd_per_search`, `max_calls_per_month`) or
on the search (`source_budgets`). See the [API reference](../api/overview.md#reference).

### Which key wins

An organisation's own key always wins over the deployment's environment key. The environment key is
a fallback, used only for an organisation that has not stored one.

### Credits

Calls made with an organisation's own key are counted against its caps, but they cost no credits:
the provider bills the organisation directly. Leads, scoring and the platform's verification are
charged as usual. A self-hosted deployment can set every cost to zero; see
[the waterfall](./waterfall.md#credits).

## The kill switch

`PROSPEKTOR_SOURCES_DISABLED` is a comma-separated list of sources and integrations that no
organisation can use. Its default is `foursquare_api,prospeo`. Setting the variable replaces that
list rather than adding to it, so keep the defaults you still want:

```sh
# switch Google Places and the generic webhook off, keep Prospeo off
PROSPEKTOR_SOURCES_DISABLED=foursquare_api,prospeo,google_places,webhook
```

Set the same value on every service. The kill switch applies to the server only: the CLI and the
MCP server ignore it, because there the key is your own.

## Every provider

| Provider | Name | Capability | Key | Page |
| --- | --- | --- | --- | --- |
| Overture Maps Places | `overture` | Discovery (default) | None | [Discovery sources](./discovery-sources.md#overture-maps-places) |
| Foursquare OS Places | `foursquare_os` | Discovery (places lake) | `PROSPEKTOR_FOURSQUARE_OS_TOKEN` | [Discovery sources](./discovery-sources.md#foursquare-os-places) |
| AllThePlaces | `alltheplaces` | Discovery (places lake) | None | [Discovery sources](./discovery-sources.md#alltheplaces) |
| Google Places | `google_places` | Discovery, server only | Organisation key, or `PROSPEKTOR_GOOGLE_PLACES_API_KEY` | [Discovery sources](./discovery-sources.md#google-places) |
| Photon | | Place suggestions while typing | None (`PROSPEKTOR_PHOTON_URL`) | [Discovery sources](./discovery-sources.md#geocoding-and-place-suggestions) |
| Nominatim | | Geocoding a region name | None | [Discovery sources](./discovery-sources.md#geocoding-and-place-suggestions) |
| Serper | `serper` | Website search, server only | `PROSPEKTOR_SERPER_API_KEY` | [Discovery sources](./discovery-sources.md#website-search) |
| Brave Search | `brave_search` | Website search, server only | `PROSPEKTOR_BRAVE_API_KEY` | [Discovery sources](./discovery-sources.md#website-search) |
| Anymail Finder | `anymailfinder` | Email finder | `PROSPEKTOR_ANYMAILFINDER_API_KEY` | [Email finders](./email-finders.md#anymail-finder) |
| Icypeas | `icypeas` | Email finder | `PROSPEKTOR_ICYPEAS_API_KEY` | [Email finders](./email-finders.md#icypeas) |
| Findymail | `findymail` | Email finder (named people) | `PROSPEKTOR_FINDYMAIL_API_KEY` | [Email finders](./email-finders.md#findymail) |
| Hunter | `hunter` | Email finder | `PROSPEKTOR_HUNTER_API_KEY` | [Email finders](./email-finders.md#hunter) |
| Prospeo | `prospeo` | Email finder (named people), organisation enricher | `PROSPEKTOR_PROSPEO_API_KEY`, or organisation key | [Email finders](./email-finders.md#prospeo) |
| Pattern guess | `pattern_guess` | Email guesses, verified | None | [Email finders](./email-finders.md#pattern-guess) |
| Apollo | `apollo` | Organisation enricher, push target | The organisation's Apollo connection | [Apollo](../integrations/apollo.md) |
| MillionVerifier | `millionverifier` | Verifier | `PROSPEKTOR_MILLIONVERIFIER_API_KEY` | [Verifiers](./verifiers.md#millionverifier) |
| ZeroBounce | `zerobounce` | Verifier | `PROSPEKTOR_ZEROBOUNCE_API_KEY` | [Verifiers](./verifiers.md#zerobounce) |
| NeverBounce | `neverbounce` | Verifier | `PROSPEKTOR_NEVERBOUNCE_API_KEY` | [Verifiers](./verifiers.md#neverbounce) |
| Anthropic, OpenAI or compatible | | Scoring and drafts | `PROSPEKTOR_ANTHROPIC_API_KEY`, `PROSPEKTOR_OPENAI_API_KEY` | [AI](../ai/index.md) |

Licences and attribution for the data sources are on [Data licences](../reference/data-licenses.md).
Tools you push leads into (HubSpot, Apollo, Clay, webhooks) are on [Integrations](../integrations/index.md).
