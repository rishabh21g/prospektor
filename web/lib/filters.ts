/* The leads table's filter and sort, to and from the URL and the API (screens.md §8.3,
   api-v2.md §8). The URL is the source of truth, so a filtered view can be linked and reloaded. */

import type { LeadFilter, LeadSort, LeadSortKey } from '@/lib/types/api'

const BOOLEANS = ['has_email', 'has_phone', 'has_website', 'verified'] as const
const TEXTS = [
  'q', 'verification', 'email_kind', 'category', 'country', 'locality', 'source', 'crawl_status',
  'pushed_to', 'list_id', 'search_id', 'created_after', 'created_before',
] as const
const NUMBERS = ['min_score', 'max_score'] as const
const SORT_KEYS: readonly LeadSortKey[] = ['score', 'confidence', 'name', 'created_at']

type Reader = { get(name: string): string | null }

export interface LeadsView {
  filter: LeadFilter
  /** Null means the API's default order (best first). */
  sort: LeadSort | null
}

export function parseSort(value: string | null | undefined): LeadSort | null {
  if (!value) return null
  const key = value.startsWith('-') ? value.slice(1) : value
  return (SORT_KEYS as readonly string[]).includes(key) ? (value as LeadSort) : null
}

/** Reads the view from a query string, ignoring anything it does not know. */
export function viewFromQuery(query: Reader): LeadsView {
  const filter: Record<string, unknown> = {}
  for (const key of BOOLEANS) {
    const value = query.get(key)
    if (value === 'true' || value === 'false') filter[key] = value === 'true'
  }
  for (const key of TEXTS) {
    const value = query.get(key)?.trim()
    if (value) filter[key] = value
  }
  for (const key of NUMBERS) {
    const raw = query.get(key)
    const value = raw === null || raw.trim() === '' ? NaN : Number(raw)
    if (Number.isFinite(value)) filter[key] = Math.min(100, Math.max(0, Math.round(value)))
  }
  return { filter: filter as LeadFilter, sort: parseSort(query.get('sort')) }
}

/** The view as ordered [key, value] pairs: the same filter always serialises the same way. */
export function viewEntries({ filter, sort }: LeadsView): [string, string][] {
  const entries: [string, string][] = []
  const values = filter as Record<string, unknown>
  for (const key of [...BOOLEANS, ...TEXTS, ...NUMBERS]) {
    const value = values[key]
    if (value === undefined || value === null || value === '') continue
    entries.push([key, String(value)])
  }
  if (sort) entries.push(['sort', sort])
  return entries
}

const VIEW_KEYS = new Set<string>([...BOOLEANS, ...TEXTS, ...NUMBERS, 'sort'])

/** Writes the view into a query string, keeping parameters that are not part of it (`lead`). */
export function viewToQuery(view: LeadsView, current?: URLSearchParams): URLSearchParams {
  const out = new URLSearchParams()
  current?.forEach((value, key) => {
    if (!VIEW_KEYS.has(key)) out.append(key, value)
  })
  for (const [key, value] of viewEntries(view)) out.set(key, value)
  return out
}

/** One canonical string per view, for cache keys and for knowing when the selection must reset. */
export const viewKey = (view: LeadsView) => viewEntries(view).map(([key, value]) => `${key}=${value}`).join('&')

/** The query string of GET /leads or GET /searches/{id}/leads. */
export function leadsQuery(request: LeadsView & { cursor?: string | null; limit?: number; includeTotal?: boolean }): string {
  const out = new URLSearchParams(viewEntries(request))
  if (request.limit) out.set('limit', String(request.limit))
  if (request.cursor) out.set('cursor', request.cursor)
  if (request.includeTotal) out.set('include_total', 'true')
  const text = out.toString()
  return text ? `?${text}` : ''
}

/** Clicking a sortable header: first click sorts by it, a second reverses, a third returns to the default. */
export function nextSort(current: LeadSort | null, key: LeadSortKey): LeadSort | null {
  const first: LeadSort = key === 'name' ? key : `-${key}`
  const second: LeadSort = key === 'name' ? `-${key}` : key
  if (current === first) return second
  if (current === second) return null
  return first
}

export const activeFilterCount = (filter: LeadFilter) => viewEntries({ filter, sort: null }).filter(([key]) => key !== 'search_id' && key !== 'list_id').length
