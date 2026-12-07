/* How numbers, places, dates and sources are written on screen. `Intl` only; no date library. */

import { KM_PER_MILE } from '@/lib/geo'

const NUMBER = new Intl.NumberFormat('en')
const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })

export const count = (value: number) => NUMBER.format(value)

/** "1 business", "212 businesses". */
export function businesses(value: number): string {
  return `${count(value)} ${value === 1 ? 'business' : 'businesses'}`
}

export const credits = (value: number) => `${count(value)} ${value === 1 ? 'credit' : 'credits'}`

/** "Austin, Travis County, Texas, United States" is "Austin" inside a sentence. */
export const shortPlace = (name: string) => name.split(',')[0].trim() || name

export type DistanceUnit = 'km' | 'mi'

export function distance(km: number, unit: DistanceUnit = 'km'): string {
  const value = unit === 'mi' ? km / KM_PER_MILE : km
  return `${count(Math.round(value * 10) / 10)} ${unit}`
}

/** An absolute date, "3 Oct 2026". Empty for a value that is not a date. */
export function day(timestamp: string | null | undefined): string {
  if (!timestamp) return ''
  const at = new Date(timestamp)
  return Number.isNaN(at.getTime()) ? '' : DAY.format(at)
}

/** "today", "yesterday", or the date. */
export function dayAgo(timestamp: string, now: Date = new Date()): string {
  const at = new Date(timestamp)
  const days = Math.floor((Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()) - Date.UTC(at.getUTCFullYear(), at.getUTCMonth(), at.getUTCDate())) / 864e5)
  if (days <= 0) return 'today'
  if (days === 1) return 'yesterday'
  return `on ${DAY.format(at)}`
}

const humanise = (id: string) => id.replace(/[_-]+/g, ' ').trim()

/* The open place datasets are one thing to a user, "Places data"; their publishers are credited
   at /attributions. A source on the customer's own key keeps its provider's name, as its terms ask. */
const PLACES = { name: 'Places data', tag: 'Places data' }

const SOURCES: Record<string, { name: string; tag: string }> = {
  overture: PLACES,
  foursquare_os: PLACES,
  alltheplaces: PLACES,
  lake: PLACES,
  brreg: { name: 'The Norwegian business register', tag: 'Register' },
  sirene: { name: 'The French business register', tag: 'Register' },
  companies_house: { name: 'Companies House', tag: 'Register' },
  site_crawl: { name: "The business's website", tag: 'Website' },
  google_places: { name: 'Your Google Places key', tag: 'Google' },
  foursquare_api: { name: 'Your Foursquare key', tag: 'Foursquare' },
  icypeas: { name: 'Email finder', tag: 'Finder' },
  hunter: { name: 'Email finder', tag: 'Finder' },
  pattern_guess: { name: 'A guessed address, then verified', tag: 'Guess' },
  serper: { name: 'A web search', tag: 'Search' },
  brave_search: { name: 'A web search', tag: 'Search' },
  apollo: { name: 'Apollo', tag: 'Apollo' },
  prospeo: { name: 'Prospeo', tag: 'Prospeo' },
}

/** The plain name of a source ("where this came from"); an unknown one is shown as it is named. */
export const sourceName = (source: string) => SOURCES[source]?.name ?? humanise(source)

/** The short form for a table cell. */
export const sourceTag = (source: string) => SOURCES[source]?.tag ?? humanise(source)

/** Counts per source as a user reads them: sources that share a name are added together. `source` is one of them, for the swatch. */
export function countsBySourceName(counts: Record<string, number>): { name: string; source: string; found: number }[] {
  const rows = new Map<string, { name: string; source: string; found: number }>()
  for (const [source, found] of Object.entries(counts)) {
    const name = sourceName(source)
    const row = rows.get(name)
    if (row) row.found += found
    else rows.set(name, { name, source, found })
  }
  return [...rows.values()]
}

/** A category id as words, for when its label is not loaded yet. */
export const categoryWords = humanise

const UNCOUNTED = /(ing|ics|s|stry|ware|care|ment)$/

function pluralWord(word: string): string {
  if (!word || UNCOUNTED.test(word)) return word
  if (/[^aeiou]y$/.test(word)) return `${word.slice(0, -1)}ies`
  if (/(ch|sh|x|z)$/.test(word)) return `${word}es`
  return `${word}s`
}

/**
 * A category label as people say it of many: the API's labels are singular and sentence case
 * ("Dental clinic", "Attorney or law firm", "Plumbing"), and the screens speak of all of them.
 */
export function pluralWords(label: string): string {
  return label
    .toLowerCase()
    .split(/\s+(or|and)\s+/)
    .map((part) => (part === 'or' || part === 'and' ? part : part.replace(/\S+$/, pluralWord)))
    .join(' ')
}

/** Where a category sits, as words. `path` holds ids from the top group down to the category itself. */
export const pathWords = (path: string[], id: string) => path.filter((step) => step !== id).map(humanise).join(', ')

/** "dentists", "dentists and orthodontists", "dentists, plumbers and electricians". */
export function listWords(words: string[]): string {
  if (words.length <= 1) return words[0] ?? ''
  return `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`
}

const VERIFICATION: Record<string, string> = {
  ok: 'Verified',
  catch_all: 'Catch-all (accepts everything, so unconfirmed)',
  invalid: 'Invalid',
  disposable: 'Disposable address',
  unknown: 'Could not be checked',
}

export const verificationWords = (value?: string | null) => (value ? (VERIFICATION[value] ?? 'Not checked') : 'Not checked')

/** Links built from lead data open only when they are web addresses (web.md §9). */
export function safeHref(url: string | null | undefined): string | null {
  if (!url) return null
  try {
    const parsed = new URL(url)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.toString() : null
  } catch {
    return null
  }
}

export const telHref = (phone: string) => `tel:${phone.replace(/[^\d+]/g, '')}`

type MailProfile = { provider: string; provider_name?: string | null; spf?: boolean; dmarc?: string | null; sender?: string | null }

const DMARC_WORDS: Record<string, string> = {
  reject: 'Mail that fails its checks is refused (DMARC reject).',
  quarantine: 'Mail that fails its checks goes to spam (DMARC quarantine).',
  none: 'A DMARC record is published, but it only reports.',
}

/** A domain's mail set-up as short sentences, the mailbox provider first. */
export function mailLines(mail: MailProfile): string[] {
  if (mail.provider === 'none') return ['This domain has no mail server, so it does not receive email.']
  const lines = [`Mailboxes are on ${mail.provider_name ?? 'a provider we could not name'}.`]
  if (mail.sender && mail.sender !== mail.provider_name) lines.push(`It sends through ${mail.sender}.`)
  lines.push(mail.spf ? 'It publishes SPF.' : 'It publishes no SPF record.')
  lines.push(mail.dmarc ? DMARC_WORDS[mail.dmarc] ?? `DMARC policy: ${mail.dmarc}.` : 'It publishes no DMARC policy.')
  return lines
}
