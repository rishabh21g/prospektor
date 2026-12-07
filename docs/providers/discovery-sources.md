---
title: Discovery sources
description: Where Prospektor finds businesses (Overture, Foursquare OS Places, AllThePlaces, Google Places), how it finds missing websites, and how it turns a region name into a map area.
---

Discovery turns a region and a category into a list of places. Overture Maps is the default and needs
nothing: no key, no account. A server deployment can add more open sources to its places lake, and
an organisation can add Google Places on its own key. Records of one business from several sources
are merged into one lead, and each value keeps the source it came from.

Licences and the attribution each source requires are on [Data licences](../reference/data-licenses.md).

## At a glance

| Source | Name | Kind | Key | CLI and MCP | Server |
| --- | --- | --- | --- | --- | --- |
| Overture Maps Places | `overture` | Open data, read per region | None | Yes | Yes, always |
| Foursquare OS Places | `foursquare_os` | Open data, ingested into the lake | `PROSPEKTOR_FOURSQUARE_OS_TOKEN` | No | When listed in `PROSPEKTOR_LAKE_SOURCES` |
| AllThePlaces | `alltheplaces` | Open data, ingested into the lake | None | No | When listed in `PROSPEKTOR_LAKE_SOURCES` |
| Google Places | `google_places` | Live API | Organisation key, or `PROSPEKTOR_GOOGLE_PLACES_API_KEY` | No | When a search names it |

## Overture Maps Places

[overturemaps.org](https://overturemaps.org). Open places data, refreshed about monthly, licensed
CDLA-Permissive-2.0. It provides names, categories, addresses, coordinates, and often a website,
phone, email and social links.

Prospektor reads the newest release from Overture's public catalogue, at most once a day. When the
catalogue cannot be reached, it uses the last release it saw. To pin a release:

```sh
export PROSPEKTOR_OVERTURE_RELEASE=2026-09-23.1
```

Overture keeps a release for about 60 days, so a pinned release stops working once Overture removes
it.

The first search in a region downloads every place in that area once, as a Parquet file, and later
searches there read it locally in milliseconds. Locally the files live under
`$PROSPEKTOR_HOME/overture/` (default `~/.prospektor`). On the server, `worker-search` keeps them in
`PROSPEKTOR_LAKE_CACHE_DIR` (default `/cache/lake`).

## The places lake

On a server deployment, the scheduler can ingest whole bulk sources into a local lake once a day, for
the countries you choose. Searches then merge them with Overture. Leave the variables empty and
searches read Overture alone.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PROSPEKTOR_LAKE_SOURCES` | empty | Bulk sources to ingest: `alltheplaces`, `foursquare_os`, comma-separated |
| `PROSPEKTOR_LAKE_COUNTRIES` | empty | Two-letter country codes to ingest, comma-separated. Empty: nothing is ingested |
| `PROSPEKTOR_LAKE_MIN_FREE_GB` | `10` | An ingest stops, to be retried the next day, with less than this free on the lake's disk |
| `PROSPEKTOR_LAKE_CACHE_DIR` | `/cache/lake` | Where the lake lives. `scheduler` and `worker-search` must share it |

A source that needs a credential the deployment lacks is skipped; searches go on without it.

### Foursquare OS Places

[Foursquare](https://foursquare.com) publishes its open places dataset under Apache-2.0 as a gated
Hugging Face dataset. To ingest it:

1. Sign in to Hugging Face and accept the gate on the `foursquare/fsq-os-places` dataset.
2. Create a read token for that account.
3. Set it on the scheduler and list the source:

```sh
PROSPEKTOR_FOURSQUARE_OS_TOKEN=hf_...
PROSPEKTOR_LAKE_SOURCES=foursquare_os
PROSPEKTOR_LAKE_COUNTRIES=AU,NZ
```

Attribution is required wherever its data is shown; see [Data licences](../reference/data-licenses.md).

### AllThePlaces

[alltheplaces.xyz](https://www.alltheplaces.xyz). Branch locations scraped from the store locators of
chains, published weekly under CC0. It is strong on brands and weak on independent businesses. Each
build is one 2.6 GB download that is split by country on disk, so give the scheduler 1 GB of memory
first (`PROSPEKTOR_SCHEDULER_MEMORY=1024M`).

```sh
PROSPEKTOR_LAKE_SOURCES=alltheplaces,foursquare_os
```

## Google Places

[Google Maps Platform](https://mapsplatform.google.com). Text Search in the Places API (New), on a
Google key. It is a server-only source: the CLI and the MCP server never use it.

Google's terms do not allow storing or exporting the business data the API returns, and Prospektor
stores and exports it. So before Google Places can run for an organisation, an owner must accept a
statement saying so, in **Settings → Data sources** or with `POST /api/v2/sources/google_places/acknowledge`.
Everything from Google is labelled `Source: Google`, stays inside that organisation, and can be
deleted with `POST /api/v2/sources/google_places/purge`.

### Keys

- **The organisation's own key** (recommended). An admin adds it under **Settings → Data sources** or with
  `PUT /api/v2/sources/google_places/credentials`. Google bills the organisation directly.
- **The deployment's key.** Set `PROSPEKTOR_GOOGLE_PLACES_API_KEY` (or `GOOGLE_PLACES_API_KEY`, or
  `GOOGLE_MAPS_API_KEY`) on `api` and `worker-search`. An organisation without its own key runs on
  this one, limited only by that organisation's search caps. **You, the operator, pay Google for
  those calls.**

An organisation's own key always wins over the deployment's.

### Running it

A search uses Google Places only when it names `google_places` in `sources` and a cap applies: the
organisation's `max_calls_per_search`, `max_usd_per_search` or `max_calls_per_month`, or the search's
own `source_budgets.google_places`. A search's budget can lower the organisation's cap, never raise it.

One request returns at most 60 places, so Prospektor first probes the area with an IDs-only request
and splits it into rectangles small enough to return everything, then fetches the full fields only
for those. The code prices a full request at 0.035 USD.

Each category the search resolves to is one pass over the whole area, so a broad word would multiply
the bill: "cleaning" resolves to eleven categories. A category whose parent is also asked for gets no
pass of its own, unless Google has a type for exactly that category (`roofing` keeps its pass under
`ceiling_and_roofing_repair_and_service`, filtered to `roofing_contractor`). Of the rest, a search
runs at most three passes: the categories Google can filter by type first, then the most general.
The estimate counts those passes and names them when some were left out.

To switch Google Places off for every organisation, add `google_places` to
`PROSPEKTOR_SOURCES_DISABLED`.

## Website search

Many places arrive without a website, which leaves nothing to crawl. Website search looks the
business up on a web search API and keeps a result only when it can be tied to the business. It runs
on the server only, on `worker-enrich`, and is off by default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PROSPEKTOR_WEBSITE_SEARCH` | off | Set to `1` to switch the stage on |
| `PROSPEKTOR_SERPER_API_KEY` | | [Serper](https://serper.dev), asked first |
| `PROSPEKTOR_BRAVE_API_KEY` | | [Brave Search API](https://brave.com/search/api/), asked after Serper |
| `PROSPEKTOR_BRAVE_STORAGE_RIGHTS` | off | Set to `1` only when your Brave plan grants storage rights in writing. Without it the Brave key is ignored |
| `PROSPEKTOR_WEBSITE_SEARCH_MAX_PER_SEARCH` | `100` | Leads of one search that may be looked up |

Set the switch and keys on `worker-enrich` and `worker-search` (which decides whether a search creates
lookups). The stage needs the switch and at least one usable key.

How a lookup works:

1. The query is the business's name and locality. Its phone number is never sent.
2. Directories, review sites, maps and marketplaces are dropped from the results.
3. A result is accepted only when its domain spells the business's name and the result shows the
   business's phone or its place. Two such candidates count as no answer: a wrong website is worse than none.
4. When the rules cannot decide and an AI model is configured, the model may choose, and its choice
   is kept only at 0.8 confidence or more.

A lookup is cached per organisation for 30 days. Leads that came from an organisation's own key
(Google Places) are never sent to a platform search provider.

## Geocoding and place suggestions

A region is a place name (`"Sydney NSW"`) or a `lat,lng` pair. A name is turned into a map area with
[Nominatim](https://nominatim.openstreetmap.org), OpenStreetMap's geocoder; no key is needed. Answers
are cached: under `$PROSPEKTOR_HOME` locally, and for 180 days in Postgres on the server.

The dashboard suggests places while you type a region, using [Photon](https://photon.komoot.io)
(OpenStreetMap data, no key). By default it calls Photon's public server under its fair-use terms.
For heavy use, run your own Photon and point the `api` service at it:

```sh
PROSPEKTOR_PHOTON_URL=https://photon.example.com/api/
```
