---
title: Data sources and licences
description: Every data source Prospektor reads, its licence, and what you must do when you use or publish the results.
---

Prospektor builds each list from open place data, from the public pages of each business's own
website, and, when you add your keys, from paid providers. This page lists each source, its licence
and your obligations. It is a summary, not legal advice: the publisher's own terms are what apply.

Below, *server* means the web app, API and workers, whether you use the hosted instance or run
your own. The web app shows the required credits at `/attributions`. If you publish lists
some other way, give the attribution in the tables below yourself.

## Open place data

| Source | Used for | Where | Licence | Attribution |
| --- | --- | --- | --- | --- |
| [Overture Maps Places](https://overturemaps.org) | Business listings: name, category, address, coordinates, and a website, phone or email where one is listed | CLI, MCP server and server. On by default. | CDLA-Permissive-2.0, with some rows under Apache-2.0 or CC0-1.0 | "© Overture Maps Foundation, overturemaps.org", plus the notices of the sources Overture draws on, listed at https://docs.overturemaps.org/attribution/ |
| [Foursquare OS Places](https://opensource.foursquare.com/os-places/) | Business listings | Server only, through the places lake | Apache-2.0 | "© 2025 Foursquare Labs, Inc. All rights reserved. Foursquare OS Places, licensed under Apache-2.0." Foursquare's NOTICE file: https://fsq-os-places-us-east-1.s3.amazonaws.com/NOTICE.txt |
| [All The Places](https://www.alltheplaces.xyz/) | Chain locations, as the chains publish them | Server only, through the places lake | CC0-1.0 | Not required |

- Overture keeps each release for about 60 days. Prospektor looks up the latest release instead of
  pinning one; `PROSPEKTOR_OVERTURE_RELEASE` pins it.
- Foursquare OS Places files are behind an account. The scheduler reads them with
  `PROSPEKTOR_FOURSQUARE_OS_TOKEN`. Which open sources the lake ingests is set by
  `PROSPEKTOR_LAKE_SOURCES` (see [discovery sources](../providers/discovery-sources.md)).

## Geocoding and place suggestions

Both services serve [OpenStreetMap](https://www.openstreetmap.org) data, licensed under the
[Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Attribution:
"© OpenStreetMap contributors" (https://www.openstreetmap.org/copyright).

| Service | Used for | Where |
| --- | --- | --- |
| [Nominatim](https://nominatim.org) (`nominatim.openstreetmap.org`) | Turning a region name into coordinates and a bounding box | CLI, MCP server and server |
| [Photon](https://photon.komoot.io) (`photon.komoot.io`) | Suggestions while a region name is typed in the web app | Server only |

No OpenStreetMap data is put into a list of businesses: only the region's centre and bounding box
are used, to choose which places to search.

The public Nominatim server's usage policy allows at most one request per second, asks every client
to identify itself, and asks that results be cached. Prospektor:

- sends the User-Agent `prospektor/0.1 (lead discovery CLI)`;
- caches every lookup: the CLI in `$PROSPEKTOR_HOME/geocode.json`, the server in the
  `geocode_cache` table for 180 days;
- holds the API's Nominatim requests to one per second across the whole deployment.

The public Photon server is offered for fair use. The API holds suggestions to five requests per
second across the deployment. To use your own Photon instance, set `PROSPEKTOR_PHOTON_URL`.

## Map tiles

The web app draws its map with tiles from [OpenFreeMap](https://openfreemap.org), in the
[OpenMapTiles](https://openmaptiles.org/) schema. The map styles are in
`web/public/map/style-light.json` and `style-dark.json`.

| Part | Licence | Attribution |
| --- | --- | --- |
| OpenMapTiles schema | CC BY 4.0 | "OpenFreeMap © OpenMapTiles. Data from OpenStreetMap." |
| Map data | ODbL 1.0 | "© OpenStreetMap contributors" |

The map shows this attribution itself. To use another tile source, set `PROSPEKTOR_MAP_TILES_URL`
on the web service: it replaces the vector tile source in both styles. The fonts (glyphs) are still
loaded from `tiles.openfreemap.org`. You are then responsible for the new source's terms and
attribution.

## Business websites

The crawler reads the public pages of each business's own website for emails, phone numbers and
social links. It honours `robots.txt`. Each value keeps the page it was read on and the date, so the
origin of every email and phone number is visible in the output (`email_sources`, `phone_sources`).

You decide how you contact the businesses on a list. The outreach and privacy law that applies to you
and to the recipient (for example GDPR, UK PECR, Canada's CASL, the US CAN-SPAM Act, Australia's Spam
Act 2003) is your responsibility. Use the suppression list to honour opt-outs.

## Google Places

Google Places runs only on the server, and only for an organisation that turns it on. The
CLI and the MCP server never call it.

| Item | Detail |
| --- | --- |
| Terms | [Google Maps Platform Terms](https://cloud.google.com/maps-platform/terms) |
| Attribution | "Source: Google", shown on every value that came from Google |
| Key | The organisation's own, stored with `PUT /api/v2/sources/google_places/credentials`; the deployment's `PROSPEKTOR_GOOGLE_PLACES_API_KEY` is the fallback for an organisation that stored none |
| Billing | Google bills the key's owner directly for every request |

Google's terms do not allow storing or exporting Google Maps content (Maps Platform
Terms, section 3.2.3). Prospektor stores the names, addresses, phone numbers, websites and coordinates
returned for a search and lets you export them. That conflicts with those terms, and the agreement
with Google is the key holder's. So before the source can be turned on, an organisation owner must
accept a statement that says this, versioned `google-places-2026-10`
(`POST /api/v2/sources/google_places/acknowledge`). The statement's full text is in
`prospektor/sources/acknowledgements.py`.

What Prospektor does to limit this:

- Everything from Google is labelled, and kept only in the organisation whose key fetched it.
  It is never shared with another organisation.
- An organisation can delete everything it holds from Google at any time:
  `POST /api/v2/sources/google_places/purge`, or the Settings → Data sources page.
- An operator can switch the source off for the whole deployment with
  `PROSPEKTOR_SOURCES_DISABLED=google_places`.

## Paid providers on your own keys

Email finders, verifiers, enrichers and web-search APIs run only with a key you supply. What you may
do with their answers is set by your agreement with each vendor.

| Provider | Kind | Terms |
| --- | --- | --- |
| [Icypeas](https://www.icypeas.com) | Email finder | Icypeas Terms of Service |
| [Hunter](https://hunter.io) | Email finder | Hunter Terms of Service |
| [Anymail Finder](https://anymailfinder.com) | Email finder | Anymail Finder Terms |
| [Findymail](https://www.findymail.com) | Email finder (named people) | Findymail Terms |
| [Prospeo](https://prospeo.io) | Email finder (named people) and enricher | Results are for the account holder's own use |
| [Apollo](https://www.apollo.io) | Enricher, on an organisation's own connection | Results are for the connecting organisation's own use |
| [MillionVerifier](https://www.millionverifier.com), [ZeroBounce](https://www.zerobounce.net), [NeverBounce](https://neverbounce.com) | Email verifiers | Each vendor's terms |
| [Serper](https://serper.dev) | Web search, for a missing website | Serper's terms |
| [Brave Search API](https://brave.com/search/api/) | Web search, for a missing website | Brave's terms forbid storing results unless your plan grants storage rights |

- Answers from finders that name people (Findymail, Prospeo) are never put in the shared cache.
- Data from Prospeo and Apollo stays with the organisation whose key fetched it. Prospeo ships
  switched off (`PROSPEKTOR_SOURCES_DISABLED` defaults to `foursquare_api,prospeo`).
- Brave is used only when `PROSPEKTOR_BRAVE_STORAGE_RIGHTS=1` states that your plan grants storage
  rights.

Setup for each provider is in [email finders](../providers/email-finders.md),
[verifiers](../providers/verifiers.md) and [discovery sources](../providers/discovery-sources.md).
