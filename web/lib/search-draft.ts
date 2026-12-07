/* The new-search form's state, to and from the URL and the API (screens.md §6). The draft
   lives in the query string, so leaving and coming back, or signing in again, loses nothing. */

import { clampRadius, MAX_RADIUS_KM } from '@/lib/geo'
import type { Category, SearchParams, SearchRegion, SearchRequest } from '@/lib/types/api'

export const DEFAULT_RADIUS_KM = 10
export const DEFAULT_LIMIT = 50
export const LIMIT_CHOICES = [50, 200, 1000] as const
export const MAX_CATEGORIES = 5
const GOOGLE = 'google_places'
/** Enrichers on the organisation's own key, in the order the waterfall asks them. */
export const ENRICHERS = ['apollo', 'prospeo']

export interface SearchDraft {
  /** Canonical category ids, at most five. */
  categories: string[]
  /** The chosen place's name; empty until one is chosen. */
  place: string
  lat: number | null
  lng: number | null
  /** The centre was dragged off the named place, so the search is sent as coordinates. */
  moved: boolean
  radiusKm: number
  /** Search the whole administrative area instead of a radius. */
  wholeArea: boolean
  /** Null is "All in the area". */
  limit: number | null
  crawl: boolean
  includePersonal: boolean
  verify: boolean
  onlyVerified: boolean
  /** Ask the platform's paid email finders for a lead the crawl left without an address. */
  findEmails: boolean
  /** Enrichers on the organisation's own key (Apollo, Prospeo) this search names. Never on by default. */
  enrichers: string[]
  /** Null leaves the API's default. */
  minConfidence: number | null
  /** Also ask Google Places, on the organisation's own key. Never on by default (screens.md §6.4). */
  google: boolean
  /** The most requests this search may make to Google; null leaves the organisation's cap. */
  googleCalls: number | null
  /** Who the customer is, for scoring and openers; often filled from the user's website. Empty is unset. */
  icp: string
  /** What is being sold, in a sentence. Empty is unset. */
  offer: string
  /** The voice of the openers. Empty leaves the API's default. */
  tone: string
}

export const EMPTY_DRAFT: SearchDraft = {
  categories: [], place: '', lat: null, lng: null, moved: false, radiusKm: DEFAULT_RADIUS_KM, wholeArea: false,
  limit: DEFAULT_LIMIT, crawl: true, includePersonal: false, verify: false, onlyVerified: false, findEmails: false, enrichers: [], minConfidence: null,
  google: false, googleCalls: null, icp: '', offer: '', tone: '',
}

type Reader = { get(name: string): string | null }

type PitchField = 'icp' | 'offer' | 'tone'
/** The pitch fields and their query names; the limits are the API's. */
const PITCH: [PitchField, string][] = [['icp', 'icp'], ['offer', 'offer'], ['tone', 'tone']]
export const PITCH_MAX: Record<PitchField, number> = { icp: 4000, offer: 4000, tone: 200 }

const finite = (text: string | null) => {
  const value = text === null || text.trim() === '' ? NaN : Number(text)
  return Number.isFinite(value) ? value : null
}

export function draftFromQuery(query: Reader, defaults: Partial<SearchDraft> = {}): SearchDraft {
  const draft = { ...EMPTY_DRAFT, ...defaults }
  const categories = (query.get('c') ?? '').split(',').map((id) => id.trim()).filter(Boolean)
  if (categories.length) draft.categories = [...new Set(categories)].slice(0, MAX_CATEGORIES)

  const place = query.get('place')?.trim()
  const [lat, lng] = (query.get('at') ?? '').split(',').map((part) => finite(part))
  if (place && lat !== null && lng !== null && lat !== undefined && lng !== undefined && Math.abs(lat) <= 90 && Math.abs(lng) <= 180) {
    draft.place = place
    draft.lat = lat
    draft.lng = lng
    draft.moved = query.get('moved') === '1'
  }

  const radius = query.get('r')
  if (radius === 'area') draft.wholeArea = true
  else if (finite(radius) !== null) draft.radiusKm = clampRadius(finite(radius)!)

  const limit = query.get('n')
  if (limit === 'all') draft.limit = null
  else if (finite(limit) !== null && finite(limit)! >= 1) draft.limit = Math.round(finite(limit)!)

  if (query.get('crawl') === '0') draft.crawl = false
  if (query.get('personal') === '1') draft.includePersonal = true
  if (query.get('verify') === '1') draft.verify = true
  if (query.get('only') === '1') draft.onlyVerified = draft.verify = true
  if (query.get('find') === '1') draft.findEmails = true
  const enrichers = (query.get('e') ?? '').split(',').map((name) => name.trim()).filter((name) => ENRICHERS.includes(name))
  if (enrichers.length) draft.enrichers = [...new Set(enrichers)]
  const confidence = finite(query.get('conf'))
  if (confidence !== null && confidence >= 0 && confidence <= 1) draft.minConfidence = confidence
  if (query.get('g') === '1') draft.google = true
  const calls = finite(query.get('gcalls'))
  if (draft.google && calls !== null && calls >= 1) draft.googleCalls = Math.round(calls)
  for (const [field, name] of PITCH) {
    const text = query.get(name)?.trim()
    if (text) draft[field] = text.slice(0, PITCH_MAX[field])
  }
  return draft
}

/** Only what differs from an empty form is written, so a fresh page has a clean address. */
export function draftToQuery(draft: SearchDraft): URLSearchParams {
  const out = new URLSearchParams()
  if (draft.categories.length) out.set('c', draft.categories.join(','))
  if (draft.place && draft.lat !== null && draft.lng !== null) {
    out.set('place', draft.place)
    out.set('at', `${draft.lat},${draft.lng}`)
    if (draft.moved) out.set('moved', '1')
  }
  if (draft.wholeArea) out.set('r', 'area')
  else if (draft.radiusKm !== DEFAULT_RADIUS_KM) out.set('r', String(draft.radiusKm))
  if (draft.limit === null) out.set('n', 'all')
  else if (draft.limit !== DEFAULT_LIMIT) out.set('n', String(draft.limit))
  if (!draft.crawl) out.set('crawl', '0')
  if (draft.includePersonal) out.set('personal', '1')
  if (draft.onlyVerified) out.set('only', '1')
  else if (draft.verify) out.set('verify', '1')
  if (draft.findEmails) out.set('find', '1')
  if (draft.enrichers.length) out.set('e', draft.enrichers.join(','))
  if (draft.minConfidence !== null) out.set('conf', String(draft.minConfidence))
  if (draft.google) out.set('g', '1')
  if (draft.google && draft.googleCalls !== null) out.set('gcalls', String(draft.googleCalls))
  for (const [field, name] of PITCH) if (draft[field].trim()) out.set(name, draft[field])
  return out
}

export const hasWhat = (draft: SearchDraft) => draft.categories.length > 0
export const hasWhere = (draft: SearchDraft) => draft.place !== '' && draft.lat !== null && draft.lng !== null
export const isComplete = (draft: SearchDraft) => hasWhat(draft) && hasWhere(draft)

/** The body of POST /searches and /searches/estimate; null until what and where are both set.
    `budgets` caps the requests of a named source when the organisation sets no cap of its own. */
export function draftToRequest(draft: SearchDraft, budgets: Record<string, number> = {}): SearchRequest | null {
  if (!isComplete(draft)) return null
  const request: SearchRequest = {
    categories: draft.categories,
    region: draft.moved ? `${draft.lat},${draft.lng}` : draft.place,
    radius_km: draft.wholeArea && !draft.moved ? null : draft.radiusKm,
    limit: draft.limit,
    crawl: draft.crawl,
    include_personal: draft.includePersonal,
    verify: draft.verify || draft.onlyVerified,
    only_verified: draft.onlyVerified,
    find_emails: draft.findEmails,
  }
  if (draft.minConfidence !== null) request.min_confidence = draft.minConfidence
  for (const [field] of PITCH) if (draft[field].trim()) request[field] = draft[field].trim()
  // A source on the organisation's key runs only when the search names it; the open data is read either way.
  const named = [...(draft.google ? [GOOGLE] : []), ...draft.enrichers]
  const caps: Record<string, number> = { ...budgets }
  if (draft.google && draft.googleCalls !== null) caps[GOOGLE] = draft.googleCalls
  if (named.length) request.sources = named
  const capped = named.filter((name) => caps[name] !== undefined)
  if (capped.length) request.source_budgets = Object.fromEntries(capped.map((name) => [name, { max_calls: caps[name] }]))
  return request
}

/** The categories a stored search ran with. One sent as free text (the CLI, an API key) has only `category`. */
export function categoryIds(params: Pick<SearchParams, 'categories' | 'category'>): string[] {
  if (params.categories?.length) return params.categories
  return (params.category ?? '').split(',').map((part) => part.trim()).filter(Boolean)
}

/** "Search again" and "Start from a past search": a stored search back into the form. */
export function draftFromSearch(params: SearchParams, region: SearchRegion | null): SearchDraft {
  return {
    ...EMPTY_DRAFT,
    categories: categoryIds(params).slice(0, MAX_CATEGORIES),
    place: region?.name ?? '',
    lat: region?.lat ?? null,
    lng: region?.lng ?? null,
    radiusKm: clampRadius(region?.radius_km ?? params.radius_km ?? DEFAULT_RADIUS_KM),
    wholeArea: region !== null && (region.radius_km ?? null) === null,
    limit: params.limit ?? null,
    crawl: params.crawl ?? true,
    includePersonal: params.include_personal ?? false,
    verify: Boolean(params.verify || params.only_verified),
    onlyVerified: params.only_verified ?? false,
    findEmails: params.find_emails ?? false,
    enrichers: (params.sources ?? []).filter((name) => ENRICHERS.includes(name)),
    minConfidence: null,
    google: params.sources?.includes(GOOGLE) ?? false,
    googleCalls: params.source_budgets?.[GOOGLE]?.max_calls ?? null,
    icp: params.icp ?? '',
    offer: params.offer ?? '',
    tone: params.tone ?? '',
  }
}

/** What differs from the defaults, for the collapsed "More options" button. */
export function optionsSummary(draft: SearchDraft): string[] {
  const out: string[] = []
  if (!draft.crawl) out.push('websites not read')
  if (draft.onlyVerified) out.push('verified emails only')
  else if (draft.verify) out.push('verification on')
  if (draft.findEmails) out.push('missing emails found')
  if (draft.enrichers.length) out.push(`${draft.enrichers.length === 1 ? 'one enricher' : `${draft.enrichers.length} enrichers`} on your key`)
  if (draft.includePersonal) out.push('personal addresses included')
  if (draft.minConfidence !== null) out.push(`confidence from ${Math.round(draft.minConfidence * 100)}%`)
  if (draft.google) out.push('Google Places on')
  return out
}

/** A first search that is one click away: a common trade in a city, where the sources are dense. */
export interface StarterSearch {
  id: string
  /** Looked up in the real category list, as the starter categories are, so it cannot go stale. */
  word: string
  /** Asked of the geocoder; the place it answers with is what the form holds. */
  place: string
  says: string
}

export const STARTER_SEARCHES: StarterSearch[] = [
  { id: 'dentists-austin', word: 'dentist', place: 'Austin, Texas', says: 'Dentists in Austin' },
  { id: 'plumbers-leeds', word: 'plumbing', place: 'Leeds, England', says: 'Plumbers in Leeds' },
  { id: 'hair-salons-sydney', word: 'hair salon', place: 'Sydney, Australia', says: 'Hair salons in Sydney' },
]

/** The form a starter fills: one category, one city, and every default. Nothing is started or spent. */
export function starterDraft(categoryId: string, place: { name: string; lat: number; lng: number }): SearchDraft {
  return { ...EMPTY_DRAFT, categories: [categoryId], place: place.name, lat: place.lat, lng: place.lng }
}

const RADIUS_STEPS = [10, 25, 50, MAX_RADIUS_KM]

/** The next radius worth trying when a search finds nothing; null once the widest has been tried. */
export const widerRadius = (km: number): number | null => RADIUS_STEPS.find((step) => step > km) ?? null

/**
 * The same search one level up the category list ("civil rights lawyers" to "attorneys or law firms");
 * a category includes everything beneath it. Top-level groups are not offered, and null means no change.
 * `known` holds each category and its parent, as far as they have loaded.
 */
export function broaden(ids: string[], known: Map<string, Pick<Category, 'parent_id'>>): string[] | null {
  const wider = ids.map((id) => {
    const parent = known.get(id)?.parent_id
    return parent && known.get(parent)?.parent_id ? parent : id
  })
  const unique = [...new Set(wider)].filter((id, _, all) => !all.some((other) => other !== id && isAncestor(other, id, known)))
  return unique.length === ids.length && unique.every((id, index) => id === ids[index]) ? null : unique
}

function isAncestor(ancestor: string, id: string, known: Map<string, Pick<Category, 'parent_id'>>): boolean {
  for (let parent = known.get(id)?.parent_id, hops = 0; parent && hops < 8; parent = known.get(parent)?.parent_id, hops += 1) {
    if (parent === ancestor) return true
  }
  return false
}
