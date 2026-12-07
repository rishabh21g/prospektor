<div align="center">

# Prospektor

**Local business leads from a region and a category: website, phone and email for every business,
and where each value came from.**

[![CI](https://github.com/rishabh21g/prospektor/actions/workflows/ci.yml/badge.svg)](https://github.com/rishabh21g/prospektor/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Python 3.14](https://img.shields.io/badge/python-3.14-blue.svg)](https://www.python.org/)
[![Buy me a coffee](https://img.shields.io/badge/buy%20me%20a%20coffee-support-orange.svg)](https://buymeachai.ezee.li/rishabh21g)

[Live app](https://prospektor.rishabh.business) · [Docs](https://prospektor.rishabh.business/docs) ·
[Self-host](docs/self-hosting/docker-compose.md) · [MCP server](docs/getting-started/mcp.md)

<img src=".github/assets/search-results.jpg" alt="A finished search: 1,640 dentists near Sydney on a map, with each email and phone tagged by its source" width="100%">

</div>

Ask for "dentists within 10 km of Leeds" and Prospektor finds the places in open datasets
(Overture Maps by default), removes duplicates, crawls each business's own website for the emails
and phone numbers it publishes, and, with your keys, fills gaps through email finders and checks
addresses with verifiers. Optional AI steps score each lead against your ideal customer and draft
a first email grounded in facts from the lead's site.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src=".github/assets/dashboard-home.jpg" alt="Dashboard home with searches, businesses found, email coverage and credits"></td>
    <td width="50%"><img src=".github/assets/new-search.jpg" alt="New search: start from your website, pick a trade and a region, see the cost first"></td>
  </tr>
  <tr>
    <td align="center"><sub>Dashboard: recent searches, coverage and credits</sub></td>
    <td align="center"><sub>New search: your website, a trade, a region, the cost up front</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src=".github/assets/landing.jpg" alt="Landing page with the MCP, CLI, API and Docker quick starts"></td>
    <td width="50%"><img src=".github/assets/docs.jpg" alt="Documentation site: architecture overview"></td>
  </tr>
  <tr>
    <td align="center"><sub>Landing page with copy-paste quick starts</sub></td>
    <td align="center"><sub>Docs: use, self-host and extend</sub></td>
  </tr>
</table>

## What you get per lead

| name | website | phones | emails | email_verified | email_sources | icp_score |
| --- | --- | --- | --- | --- | --- | --- |
| Northside Dental | https://northsidedental.example | +44 113 496 0000 | hello@northsidedental.example | ok | https://northsidedental.example/contact | 82 |

Plus category, address, coordinates, socials, the date each value was fetched, MX and verifier
results, confidence and crawl status. Personal addresses are left out unless you ask for them, and
a suppression list keeps opted-out businesses out of every result.

## Quick start

### MCP server (Claude Code, Claude Desktop, Cursor)

```sh
claude mcp add prospektor -- uvx --from git+https://github.com/rishabh21g/prospektor prospektor-mcp
```

Then ask: *"Find cafes in Bristol with an email address."* Tools: `estimate_leads`, `search_leads`,
`enrich_site`, `build_icp`, `draft_email`. It also installs as a Claude Code plugin:
`/plugin marketplace add rishabh21g/prospektor`, then `/plugin install prospektor@prospektor`.
See [docs/getting-started/mcp.md](docs/getting-started/mcp.md).

### CLI

Needs [uv](https://docs.astral.sh/uv/); `uvx` fetches Python 3.14 if you do not have it.

```sh
uvx --from git+https://github.com/rishabh21g/prospektor prospektor search "dentist" \
  --region "Leeds" --radius 10km --out leads.csv
```

No account and no database: caches and the suppression list live in `~/.prospektor`.
See [docs/getting-started/cli.md](docs/getting-started/cli.md).

### Docker Compose (self-hosted)

```sh
git clone https://github.com/rishabh21g/prospektor && cd prospektor
cp .env.example .env      # set PROSPEKTOR_PUBLIC_ORIGIN and generate the secrets it lists
docker compose up -d      # web on 127.0.0.1:3220; put a reverse proxy with HTTPS in front
```

The whole stack (web, API, three workers, scheduler, Postgres, Redis, backups) fits on a 4 GB VPS.
See [docs/self-hosting/docker-compose.md](docs/self-hosting/docker-compose.md).

### Hosted

Sign up in the web app, run a search on the map, export CSV or push to your CRM, and create API
keys for programs. See [docs/getting-started/hosted.md](docs/getting-started/hosted.md) and the
[API quickstart](docs/getting-started/first-search.md).

## Bring your own keys

Every paid provider is optional and uses your own key: from environment variables when you self-host
or use the CLI and MCP server, or per organisation in the web app's settings.

| Family | Providers |
| --- | --- |
| Discovery | Overture Maps (default, free), Foursquare OS Places, AllThePlaces, Google Places |
| Website search | Serper, Brave |
| Email finders | Anymailfinder, Icypeas, Findymail, Hunter, Prospeo |
| Verifiers | MillionVerifier, ZeroBounce, NeverBounce |
| AI | Anthropic, OpenAI, or any OpenAI-compatible endpoint (OpenRouter, Ollama, LM Studio) |
| Integrations | HubSpot, Apollo, Clay, signed webhooks for Zapier, n8n and Make |

With `auto`, finders and verifiers run as a waterfall, cheapest first, and stop at the first
confident answer. See [docs/providers](docs/providers/index.md).

## Architecture at a glance

```text
 browser ─► proxy ─┬─ /     ─► web (Next.js)
                   └─ /api  ─► api (FastAPI) ─► Redis queue ─► worker-search ─► places lake
                                  │                        ├─► worker-crawl
                                  ▼                        └─► worker-enrich ─► finders, verifiers, AI, CRMs
                               Postgres ◄── scheduler (sweeps, expiry, lake ingest)
```

One Python image runs every backend role. The CLI and the MCP server run the same pipeline
in-process. See [docs/architecture](docs/architecture/overview.md).

## Documentation

| | |
| --- | --- |
| [Getting started](docs/getting-started/hosted.md) | Hosted app, MCP, CLI, API quickstart |
| [Self-hosting](docs/self-hosting/index.md) | Docker Compose, Dokploy, configuration, backups, security |
| [Providers](docs/providers/index.md) | Discovery sources, email finders, verifiers, the waterfall |
| [AI](docs/ai/index.md) | Scoring, grounded drafts, ICP from your website |
| [Integrations](docs/integrations/index.md) | HubSpot, Apollo, Clay, webhooks |
| [API](docs/api/overview.md) | Authentication, errors, idempotency, reference |
| [Architecture](docs/architecture/overview.md) | Services, pipeline, data model, scaling |
| [Reference](docs/reference/cli.md) | CLI options, data licences, glossary |

## Responsible use

You are responsible for complying with the outreach and privacy law that applies to you and to the
people you contact (for example GDPR and PECR, CAN-SPAM, CASL). The crawler reads only pages
businesses publish and respects `robots.txt`; personal addresses stay out by default and a
suppression list is honoured everywhere. It is not legal advice.

## Contributing

Bug reports, fixes and focused features are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and
[docs/contributing/development.md](docs/contributing/development.md). Security issues go through
[SECURITY.md](SECURITY.md), not public issues.

## Support

If Prospektor saves you time, you can [buy me a coffee](https://buymeachai.ezee.li/rishabh21g) or
sponsor the project on [GitHub Sponsors](https://github.com/sponsors/rishabh21g).

## License

[GNU Affero General Public License v3.0](LICENSE). If you run a modified version as a network
service, you must offer its source to its users. Third-party notices are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md); data source licences are in
[docs/reference/data-licenses.md](docs/reference/data-licenses.md).
