/* What the Data sources screen works out from a source (screens.md §12). Pure. */

import { DEFAULT_LIMIT, ENRICHERS } from '@/lib/search-draft'
import type { Source, SourceCaps, SourcePurgeState } from '@/lib/types/sources'

/** The public page that credits the open datasets (compliance.md N7). */
export const ATTRIBUTION_HREF = '/attributions'

export type SourceGroup = 'included' | 'own_key' | 'unavailable'

/** Which of the page's three groups a source is listed in. */
export function groupOf(source: Source): SourceGroup {
  if (!source.available) return 'unavailable'
  return source.credential_scope === 'org' ? 'own_key' : 'included'
}

/** The statement's paragraphs, and the sentence the owner ticks: the API sends it as the last paragraph. */
export function statementParts(text: string | null | undefined): { paragraphs: string[]; accept: string } {
  const parts = (text ?? '').split(/\n{2,}/).map((part) => part.trim()).filter(Boolean)
  return { paragraphs: parts.slice(0, -1), accept: parts[parts.length - 1] ?? '' }
}

export const needsAcceptance = (source: Source) => source.acknowledgement.required && !source.acknowledgement.current
export const hasKey = (source: Source) => Boolean(source.connection?.configured)
export const purgeRunning = (state: SourcePurgeState | undefined) => state?.last_purge?.status === 'queued' || state?.last_purge?.status === 'running'

export type SourceState = 'needs_acceptance' | 'no_key' | 'needs_attention' | 'on' | 'off'

/** One state per row, most pressing first. */
export function stateOf(source: Source): SourceState {
  if (needsAcceptance(source)) return 'needs_acceptance'
  if (!hasKey(source)) return 'no_key'
  if (source.status === 'error') return 'needs_attention'
  return source.enabled ? 'on' : 'off'
}

export const STATE_WORDS: Record<SourceState, string> = {
  needs_acceptance: "Needs an owner's acceptance",
  no_key: 'No key yet',
  needs_attention: 'Needs attention',
  on: 'On',
  off: 'Off',
}

const CAP_KEYS = ['max_calls_per_search', 'max_usd_per_search', 'max_calls_per_month'] as const
export type CapKey = (typeof CAP_KEYS)[number]
export type CapText = Record<CapKey, string>

export function capText(settings: Source['settings']): CapText {
  const text = (key: CapKey) => (typeof settings[key] === 'number' ? String(settings[key]) : '')
  return { max_calls_per_search: text('max_calls_per_search'), max_usd_per_search: text('max_usd_per_search'), max_calls_per_month: text('max_calls_per_month') }
}

/** The caps as the API takes them: an empty box removes the cap. Null when a box holds no valid number. */
export function capsFrom(text: CapText): SourceCaps | null {
  const caps: SourceCaps = {}
  for (const key of CAP_KEYS) {
    const raw = text[key].trim()
    if (raw === '') {
      caps[key] = null
      continue
    }
    const value = Number(raw)
    const whole = key !== 'max_usd_per_search'
    if (!Number.isFinite(value) || value < 0 || (whole && !Number.isInteger(value))) return null
    caps[key] = value
  }
  return caps
}

/** A search names this source only with a cap on its requests, from here or from the search itself. */
export const hasSearchCap = (source: Source) =>
  typeof source.settings.max_calls_per_search === 'number' || typeof source.settings.max_usd_per_search === 'number'

/** The source a search can add on the organisation's own key (screens.md §6.4). */
export const GOOGLE_PLACES = 'google_places'
/** The request cap a search sends when neither it nor the organisation sets one. */
export const DEFAULT_SEARCH_CALLS = 10
/** A page of Google's Text Search holds at most this many places (google-places.md §3). */
export const PLACES_PER_CALL = 20

/** The sources a search may name beside the open data: on the organisation's key, and not switched off for the platform. */
export const searchSources = (sources: Source[] | undefined) => (sources ?? []).filter((source) => source.available && source.credential_scope === 'org' && source.name === GOOGLE_PLACES)

/** The enrichers a search may name on the organisation's own key (Apollo, Prospeo), in waterfall order. */
export const enricherSources = (sources: Source[] | undefined) =>
  ENRICHERS.flatMap((name) => (sources ?? []).filter((source) => source.name === name && source.available && source.credential_scope === 'org'))

/** An enricher may make two requests a lead (company, then one person); with no cap of the organisation's, the search sends one. */
export function enricherBudgets(enrichers: Source[], limit: number | null): Record<string, number> {
  const most = 2 * (limit ?? DEFAULT_LIMIT)
  return Object.fromEntries(enrichers.filter((source) => !hasSearchCap(source)).map((source) => [source.name, most]))
}

/** Accepted, keyed, working and switched on: a search may name it. */
export const readyForSearch = (source: Source) => source.available && stateOf(source) === 'on'

export const orgCallCap = (source: Source) => (typeof source.settings.max_calls_per_search === 'number' ? source.settings.max_calls_per_search : null)

/** The request cap a search sends: its own, never above the organisation's; a default when neither sets one. */
export function searchCalls(source: Source, asked: number | null): number | null {
  const org = orgCallCap(source)
  if (asked !== null) return org === null ? asked : Math.min(asked, org)
  return hasSearchCap(source) ? null : DEFAULT_SEARCH_CALLS
}
