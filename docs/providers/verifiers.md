---
title: Email verifiers
description: The email verification providers, their verdicts, the free MX check, and how to verify from the CLI, the MCP server and the API.
---

A verifier asks the mail server whether a mailbox exists, without sending mail. Prospektor uses it
to label every address on a lead, to drop the bad ones when you ask for verified addresses only, and
to vet every address an [email finder](./email-finders.md) returns. Set one or more keys; with
`PROSPEKTOR_EMAIL_VERIFIERS=auto` (the default) they are asked cheapest first.

## At a glance

| Provider | Name | Key | USD per 1,000 checks |
| --- | --- | --- | --- |
| MillionVerifier | `millionverifier` | `PROSPEKTOR_MILLIONVERIFIER_API_KEY` | 1.78 |
| ZeroBounce | `zerobounce` | `PROSPEKTOR_ZEROBOUNCE_API_KEY` | 6.49 |
| NeverBounce | `neverbounce` | `PROSPEKTOR_NEVERBOUNCE_API_KEY` | 8 |

Each key is also read without the `PROSPEKTOR_` prefix (`MILLIONVERIFIER_API_KEY`). The prices are
the ones the code declares and set the `auto` order only. To choose the order yourself:

```sh
PROSPEKTOR_EMAIL_VERIFIERS=zerobounce,millionverifier
```

The next verifier is asked only when the one before answered `unknown` or `catch_all`, or failed.
The [waterfall](./waterfall.md#the-verifier-chain) page has the details.

## Verdicts

Every verifier's answer is mapped to one of five verdicts:

| Verdict | Meaning | Kept with `only_verified` |
| --- | --- | --- |
| `ok` | The mailbox exists | Yes |
| `catch_all` | The domain accepts every address, so this one cannot be confirmed | No |
| `invalid` | The mailbox does not exist, or the address must not be mailed | No |
| `disposable` | A throwaway or forwarding address | No |
| `unknown` | The verifier could not tell | No |

`ok` is the only verdict a verifier vouches for. A found address is attached to a lead with `ok` or
`catch_all`. Push targets never choose an `invalid` or `disposable` address as a lead's primary email
or as a contact.

## MillionVerifier

[millionverifier.com](https://www.millionverifier.com). The cheapest of the three, so first in `auto`.
Each check costs one credit, repeats included; results MillionVerifier calls risky are not charged.
Its `error` result is retried once and then counts as no answer.

- Key: `PROSPEKTOR_MILLIONVERIFIER_API_KEY` (or `MILLIONVERIFIER_API_KEY`)
- Price used for ordering: 1.78 USD per 1,000

## ZeroBounce

[zerobounce.net](https://www.zerobounce.net). An `unknown` answer is not charged by ZeroBounce.
Its statuses map as follows: `valid` is `ok` and `catch-all` is `catch_all`; `spamtrap`, `abuse`
and `do_not_mail` are `invalid`; a disposable or forwarding address is `disposable`. A role address
such as `info@` that ZeroBounce marks `do_not_mail` stays `ok`, since that is how a local business is
reached, and a role address on a catch-all domain is `catch_all`.

- Key: `PROSPEKTOR_ZEROBOUNCE_API_KEY`
- Price used for ordering: 6.49 USD per 1,000

## NeverBounce

[neverbounce.com](https://neverbounce.com). `valid` is `ok`, `catchall` is `catch_all`; `invalid`,
`disposable` and `unknown` keep their names.

- Key: `PROSPEKTOR_NEVERBOUNCE_API_KEY`
- Price used for ordering: 8 USD per 1,000

## The free MX check

Before any verifier, Prospektor looks up each address's domain in DNS. A domain with no mail server
cannot receive mail. The result is stored per address as `mx` (`true`, `false`, or unset when the
lookup did not answer) and exported as `email_mx` (`yes`, `no`, `unknown` in CSV). It needs no key
and costs nothing. It runs with the crawl, so a search with the crawl off skips it.

## Verifying from the CLI

```sh
export MILLIONVERIFIER_API_KEY=...
uv run prospektor search dentist --region "Sydney NSW" --verify
uv run prospektor search dentist --region "Sydney NSW" --only-verified
```

| Flag | Effect |
| --- | --- |
| `--verify` | Check every address and record the verdict in `email_verified` and `email_verified_by` |
| `--only-verified` | Keep only `ok` addresses. Implies `--verify` |

Without a key, `--verify` stops with "Email verification needs a verifier API key". Answers are
cached for 30 days in `$PROSPEKTOR_HOME/verify.sqlite`, so a re-run does not pay twice.

## Verifying from the MCP server

`search_leads` takes `verify` and `only_verified`. Each email then carries `verification` and
`verified_by`. Put the verifier key in the MCP server's environment; see
[MCP setup](../getting-started/mcp.md).

## Verifying on the server

Add `verification` to `PROSPEKTOR_FEATURES` on the `api` service, and set the verifier keys on
`worker-enrich`. A search then accepts `verify` and `only_verified`. Each verdict costs
`PROSPEKTOR_CREDITS_PER_VERIFIED_EMAIL` (default 1), including answers served from the shared
30-day cache; `unknown` and failed lookups are free. When a verifier refuses its key, the lookups
stop for the rest of the task and the addresses stay unverified.
