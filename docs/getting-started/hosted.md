---
title: The web app
description: Run a search, read the leads and their sources, and download or send them from the Prospektor web app.
---

The web app is the dashboard of a Prospektor server: you pick a kind of business and a place, it
finds the businesses, reads their websites, and lists each one with its website, phone and email and
where each value came from. Everything here applies to any Prospektor instance, whether someone runs
it for you or you [run your own](../self-hosting/index.md).

## Sign up

1. Open your instance and choose **Sign up** (`/signup`). Give your name, email and a password.
2. Confirm your email with the link you are sent. Downloading, sharing and creating an API key wait
   until you do.
3. Signing up creates an organisation with you as its owner and gives it starting credits (500 by
   default; the operator sets `PROSPEKTOR_SIGNUP_CREDITS`).

The first screen after sign-up is **Welcome**, with a few starter searches you can run as they are.

## Run a search

Choose **New search** (`/app/searches/new`).

| Field | What to enter |
|---|---|
| Kind of business | Type a word (`dentist`, `plumber`) and pick a category, or browse the category tree. You can pick several. |
| Place | A town, region or country. The map shows the area. Set a radius to search a circle around the centre instead of the place's own bounds. |
| More options | Read each business's website (on by default), check that each email can receive mail, keep only verified emails, include personal-looking addresses (off by default), and the minimum listing confidence under **Advanced**. |

Before you start, the form shows how many businesses the area holds and the most the search can
cost. Nothing is spent until you start, and you are charged only for the businesses that are kept.
Options that need a provider the server does not run (email checking, for example) are hidden or
marked as not available.

## Watch it run

The search page fills in as the search works:

- Progress by stage, with counts of businesses found and how many have a website, phone and email.
- Listings by source, websites read, and credits used so far.
- The businesses themselves, in a table and on a map (**Hide map** / **Show map**).

You can leave the page: the search keeps running and stays on **Home** and under **Searches**.
**Stop search** asks whether to keep what was found or discard it.

When it finishes, filter the table (**Has email**, **Has phone**, **Verified**, by email kind, or by
name or website), tick the rows you want, or keep them all. **Search again nearby** and **Widen the
area** start a follow-up search.

## Open a lead

Click a business to open it. The lead page shows:

| Section | What it holds |
|---|---|
| Contacts | Each email and phone, marked as a shared inbox or a personal address, with its verification result when it was checked. |
| Sources | Where each value came from: the open places data, the page of the business's own website it was read on, or the provider that found it. The site's crawl outcome is stated (read, blocked, refused by robots.txt, or not answering). |
| Email set-up | The mail provider read from the domain's public DNS when its emails were checked. |
| Why this score, Opener | Present when the search was scored against an ideal customer: the 0-100 score with its reasons, and a drafted opener. Scoring and email drafts are started from the API, the CLI or the MCP server, not from the web app; see [AI features](../ai/index.md). |
| Activity | What has happened to the lead. |

**Leave out** adds the business to the suppression list, so it never appears again in a search,
download or send.

All leads from every search are also under **Leads**.

## Download

Select leads and choose **Send**, then **Download**:

- **CSV**: one row per business, with where each value came from.
- **JSON lines**: every field, one business per line.

A download costs no credits. Large files are prepared in the background; the dialog tells you when
the file is ready.

## Share results

**Share** on a finished search creates a read-only link to its list. Anyone with the link can read
it, without an account, until the link ends. You choose how long it lasts and a heading, and you can
revoke it from the same dialog.

## Send to your tools

**Integrations** connects the tools you push leads into: HubSpot, Apollo, a Clay table, or any
webhook (Zapier, n8n, Make). Once connected, **Send** on a search or on **Leads** offers them next to
the download. Each send is kept under **Integrations** with its record-by-record result. Only the
tools the server's operator has set up are listed. See [integrations](../integrations/index.md).

## Settings

| Page | What you do there |
|---|---|
| Data sources | See the sources every search draws on, and add your own key for a source that runs on one (Google Places, for example). Keys are tested with one request, stored encrypted and never shown again. Apollo takes no key: link it to your Apollo connection from Integrations. You can cap requests per search and per month. |
| Suppression list | Add emails or domains, import a CSV or text file (up to 10 MB), and check whether a value is on the list. A domain leaves out every address on it. Entries are stored hashed. Only admins can import or remove entries. |
| Usage and credits | Credits used per day, what used them, and the credit ledger. |
| API keys | Create keys for your own code (admins and owners). See below. |
| Team | Invite people by email, change roles (member, admin, owner), transfer ownership, or leave. |
| Organisation | Name, default country, kilometres or miles, how long data is kept, export everything, delete the organisation (admins and owners). |
| Your account | Name, password, theme and table density, signed-in sessions (sign out everywhere), and deleting your account. |

When the server has no email set up, an invitation shows a link for you to send yourself.

## API keys

**Settings → API keys → Create a key.** Give it a label and pick what it may do:

| Scope | Label | Allows |
|---|---|---|
| `read` | Read | See searches, leads, lists and usage. |
| `write` | Write | Run searches, change lists and export. |
| `enrich` | Lookups | Look up one business at a time. On its own, this is the key for Clay. |

You confirm with your password. The key (`pk_live_…`) is shown once: copy it then. Use it as
`Authorization: Bearer pk_live_…`; [first search over the API](./first-search.md) walks through a
search with curl.
