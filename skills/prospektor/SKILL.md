---
name: prospektor
description: Find local-business leads (name, website, phone, email, address) for a business category in a region using the Prospektor MCP tools, optionally scored against an ideal customer profile with a drafted outreach opener. Use when the user wants a prospect or lead list of local businesses ("dentists in Sydney", "plumbers within 20km of Leeds"), wants to know how many such businesses exist, wants to know which of them best fit what they sell, or wants the contact details a specific business publishes on its website.
---

# Prospektor

Prospektor turns a region plus a business category into a deduplicated list of local businesses. Businesses come from Overture Maps (open data); emails and phones are then read from each business's own website. When the user has set email finder keys, a business whose site published no address is also put to those providers. Nothing is guessed: every contact has a `source` (`overture`, `crawl` with the `page` it was found on, or the finder that found it, such as `anymailfinder`).

The tools come from the `prospektor` MCP server, which this plugin starts with `uvx`. If they are not available, the user can add the server with one command:

```sh
claude mcp add prospektor -- uvx --from git+https://github.com/rishabh21g/prospektor prospektor-mcp
```

or install the plugin with `/plugin marketplace add rishabh21g/prospektor` and `/plugin install prospektor@prospektor`. It needs `uv` installed. Provider keys are read from the environment Claude Code was started in.

## When to use

- The user asks for businesses of a type in a place, for outreach, market sizing or research.
- The user asks how many of some business type exist in an area: `estimate_leads` alone answers this.
- The user has one business website and wants its published contacts: `enrich_site`.

Do not use it for individual people, for consumers, or for companies that are not local businesses with a physical presence (SaaS vendors, enterprises): the data is places on a map.

## Usual flow

1. **Estimate.** Call `estimate_leads(category, region, radius_km)`. It is quick and does no crawling. Check that `region.name` is the place the user meant and that `categories` are the right business types. Tell the user how many businesses match and how many already have a website, phone or email.
2. **Search.** Call `search_leads(category, region, radius_km, limit, crawl)`, adding `icp` when fit matters (below). Start with the default `limit` of 50 (the maximum is 200 per call). A crawl takes roughly 1-3 minutes per 50 leads the first time and is cached afterwards. Use `crawl=false` when the user only needs names, websites and phones, or wants a fast preview.
3. **Present.** Lead with the summary: where, which categories, how many returned, fill rates. Then show the leads as a table (name, website, phone, email, address). Keep each email's `kind` visible, and mention where a contact came from when it matters.

## Scoring against an ideal customer

When the user says who they sell to or what they sell ("which of these would want online booking software?"), pass `icp` to `search_leads`:

- `icp`: the ideal customer in plain words, as specific as the user was ("family dental practices with two or more dentists and no online booking"). Ask if they have not said; do not invent one.
- `offer`: what the user sells, if they said. It shapes the openers.
- `tone`: only if the user asked for one. `score_threshold` (default 60): leads at or above it get an opener.

Scoring needs `crawl=true`. Each scored lead has a `score` (0-100), `reasons`, and, above the threshold, an `angle` and an `opener`. Leads come best fit first. Present score and the main reason in the table, and show openers for the top few rather than all of them.

- A lead with no `score` had no website or one that could not be read. That is unknown fit, not poor fit.
- Scores are a model's reading of the business's website against the ICP: a way to order a list, not a fact about the business. Say so if the user treats a score as certain.
- Openers are drafts built only from what the site says. The user should read and edit them before sending.
- Scoring costs the user money on their own Anthropic key (`summary.scoring.cost_usd` reports it) and takes longer, so do not add `icp` unless fit matters to the request. Keep `limit` modest.
- If the tool error says `ANTHROPIC_API_KEY is not set`, the search still works without `icp`; the user sets the key in the environment Claude Code starts from.

For a single known business, skip the flow and call `enrich_site(url)`.

## Verifying emails

Pass `verify=true` to `search_leads` when the user wants to know which addresses will actually accept mail, typically just before outreach. Each email then carries `verification`: `ok`, `catch_all`, `invalid`, `disposable` or `unknown`. `only_verified=true` keeps just the `ok` addresses (leads stay, some without an email).

- Only `ok` means the mailbox was confirmed. `catch_all` means the domain accepts anything, so the address may or may not exist; say so rather than calling it verified.
- Each verified email also has `verified_by`: the verifier that answered. With several verifier keys set (MillionVerifier, ZeroBounce, NeverBounce), the cheapest is asked first and the next only when it answers `unknown` or `catch_all`.
- Verification spends the user's own verifier credits, one per address not already cached, so use it when asked or when deliverability matters, not by default.
- If the tool error says a verifier key is missing, the search still works without `verify`; the user sets `MILLIONVERIFIER_API_KEY`, `ZEROBOUNCE_API_KEY` or `NEVERBOUNCE_API_KEY` in the environment Claude Code starts from.

## Email finders

When the user has set finder keys (`ANYMAILFINDER_API_KEY`, `ICYPEAS_API_KEY`, `HUNTER_API_KEY`) and a verifier key, `search_leads` asks the finders, cheapest first, for each crawled business that published no usable address, and keeps a found address only once the verifier accepts it. Nothing else changes in how you call it. Such an email's `source` names the finder. Finders spend the user's own credits with those providers; mention this when a search found many addresses that way. Without finder keys, nothing is asked.

## Parameters

- `category`: plain words ("dentist", "coffee shop"); comma-separate several. If a tool error says no category matches, retry with one of its suggestions or ask the user which they meant.
- `region`: a place name with enough context to be unambiguous ("Springfield, Illinois"), or `"lat,lng"`, which requires `radius_km`.
- `radius_km`: a circle around the region centre. Without it the place's own bounds are used, which for a city can be large. Prefer a radius when the user says "near" or "around".
- Results are ordered by data confidence, not distance or quality. `limit` keeps the top N.

## Limits to be honest about

- **Coverage varies by country and category.** Overture is strong for storefront businesses in the US, UK, Australia and western Europe, and thinner elsewhere and for trades without premises. A low count may mean thin data, not few businesses. Say so rather than presenting the list as complete.
- **Emails are mostly shared inboxes** (`kind: generic`, such as info@ or reception@). Addresses that look like a named person's are left out, as is anything on the user's suppression list. Many businesses publish no email at all; expect a fill rate well under 100%.
- **`mx: true` means the domain accepts mail, not that the mailbox exists.** Addresses are not verified unless `verify` was used (finder addresses are always verified before they are kept).
- **Some sites cannot be read.** `crawl_status` is `robots` (the site disallows crawling, which Prospektor respects), `blocked` (bot protection) or `error`. Those leads keep their map data only.
- **No background jobs or Prospektor credits here.** Every call runs to completion; there is no job polling. The MCP server is local and needs no Prospektor account: `estimate_leads` returns counts, not a price. Only the user's own provider keys (AI, finders, verifiers) cost anything.
- Large areas are slow. Narrow with `radius_km` or split into several calls instead of asking for everything at once.

## Responsible use

These are published business contacts, intended for business outreach. The user is legally responsible for how they use them: anti-spam and privacy law differ by country (CAN-SPAM, GDPR/PECR, the Australian Spam Act, do-not-call registers). Mention this once when handing over a list for outreach; do not help with harassment or with contacting people who have asked not to be contacted.
