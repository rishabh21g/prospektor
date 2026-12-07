/* The mock backend's searches, leads and exports (PROSPEKTOR_API_MOCK=1). A search's state is a
   function of the time since it was started, so nothing here runs on a timer: it plays
   queued, discovering, crawling, finishing and done as the clock is read. Not the API; close
   enough to docs/07-api/api-v2.md §7 to §10 to walk the screens. Invented data only. */

import { canonicalJson } from '@/lib/idempotency'
import { viewFromQuery, viewKey } from '@/lib/filters'
import { destination } from '@/lib/geo'
import type {
  BulkAction, Contact, Estimate, ExportCreate, ExportJob, ExportSelection, Lead, LeadDetail, LeadFilter, LeadsPage, Page, Search, SearchProgress,
  SearchRequest, SearchStatus, SearchStatusEvent, SearchSummary,
} from '@/lib/types/api'
import { candidatesIn, categoryExists, labelFor, nounsFor, placeFor } from './catalog'
import { adjustBalance, balanceOf, COSTS, MockError, nextId } from './store'

const SOURCES = ['overture', 'foursquare_os', 'alltheplaces']
const DISCOVER_MS = 4_000
const QUEUE_MS = 1_000
const FINISH_MS = 1_000
const CANCEL_MS = 1_500

interface MockLead {
  lead: Lead
  /** Emails that only appear once the website has been read. */
  siteEmails: Contact[]
  crawl: Lead['crawl_status']
}

interface MockSearch {
  id: string
  orgId: string
  userId: string
  params: SearchRequest
  place: ReturnType<typeof placeFor>
  createdAt: number
  found: number
  leads: MockLead[]
  /** Leads with an email before, and after, their website is read: prefix counts by position. */
  emailsAt: number[]
  crawlMs: number
  reserved: number
  settled: boolean
  cancel?: { at: number; keep: boolean }
  failure?: { code: string; message: string }
  errorCode?: string
  removed: Set<string>
}

interface MockExport {
  job: ExportJob
  orgId: string
  createdAt: number
  rows: Lead[]
}

interface World {
  searches: Map<string, MockSearch>
  exports: Map<string, MockExport>
  idempotent: Map<string, { body: string; response: unknown }>
  seeded: Set<string>
}

const holder = globalThis as typeof globalThis & { __pkMockWorld?: World }
const world = (holder.__pkMockWorld ??= { searches: new Map(), exports: new Map(), idempotent: new Map(), seeded: new Set() })

/* Deterministic randomness, so a search shows the same businesses on every read. */
function rng(seed: string) {
  let state = 2166136261
  for (let index = 0; index < seed.length; index += 1) state = Math.imul(state ^ seed.charCodeAt(index), 16777619)
  return () => {
    state |= 0
    state = (state + 0x6d2b79f5) | 0
    let t = Math.imul(state ^ (state >>> 15), 1 | state)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

const FIRST = ['Harbour', 'North', 'Kingsway', 'Old Mill', 'Riverside', 'Station', 'Market', 'Hilltop', 'Bayview', 'Orchard', 'Foundry', 'Chapel', 'Meadow', 'Quarry', 'Lantern', 'Saltwater', 'Cedar', 'Bridge', 'Granary', 'Elm', 'Wharf', 'Beacon', 'Copper', 'Juniper', 'Linden', 'Marlow', 'Pioneer', 'Regent', 'Summit', 'Tannery', 'Union', 'Victoria', 'Willow', 'Abbey', 'Brook', 'Crescent', 'Dockside', 'Eastgate', 'Fernhill', 'Glebe', 'Heron', 'Ivy', 'Kestrel', 'Larch', 'Mulberry', 'Newland', 'Osprey']
const SECOND = ['Street', 'Park', 'Quay', 'Road', 'Green', 'Square', 'Lane', 'Cross', 'Gate', 'Point', 'Row', 'Terrace', 'Court', 'Hill', 'Yard', 'Place', 'Walk', 'Grove', 'Corner', 'Junction', 'Heights', 'Fields', 'Wood', 'Vale', 'Rise', 'Bank', 'Common', 'Mews', 'Parade', 'Arcade', 'Circus', 'End', 'View', 'Way', 'Close', 'Drive', 'Reach', 'Side', 'Bay', 'Ridge', 'Landing', 'Garden', 'Crossing']
const SUBURBS = ['Northside', 'Harbour Point', 'Old Town', 'Eastgate', 'Riverside', 'Westfield', 'Hilltop', 'Southbank', 'Marketside', 'The Quays', 'Parklands', 'Millbrook']
const INBOXES = ['info', 'hello', 'reception', 'enquiries', 'office', 'contact', 'bookings', 'team']
const PEOPLE = ['sam', 'priya', 'alex', 'jordan', 'maria', 'chen', 'tom', 'aisha']

const DIAL: Record<string, string> = { AU: '+61 2', GB: '+44 113', US: '+1 512', IE: '+353 1', CA: '+1 416', NZ: '+64 9', FR: '+33 4' }

const slug = (text: string) => text.toLowerCase().replace(/&/g, 'and').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')

function contact(value: string, source: string, at: number, extra: Partial<Contact> = {}): Contact {
  return { value, source, page: null, confirmed: false, kind: null, mx: null, verification: null, verified_at: null, fetched_at: new Date(at).toISOString(), key_owner: 'platform', ...extra }
}

function buildLeads(search: Pick<MockSearch, 'id' | 'params' | 'place' | 'createdAt'>, total: number): MockLead[] {
  const random = rng(search.id)
  const categories = search.params.categories ?? []
  const radius = search.params.radius_km ?? 20
  const lakeAt = search.createdAt - 11 * 864e5
  const crawledAt = search.createdAt + DISCOVER_MS
  const out: MockLead[] = []
  for (let index = 0; index < total; index += 1) {
    const category = categories[index % Math.max(1, categories.length)] ?? 'dentist'
    const nouns = nounsFor(category)
    const name = `${FIRST[index % FIRST.length]} ${SECOND[Math.floor(index / FIRST.length + index * 7) % SECOND.length]} ${nouns[index % nouns.length]}`
    const domain = `${slug(name)}.example`
    const hasWebsite = random() < 0.82
    const [lng, lat] = destination([search.place.lng, search.place.lat], radius * Math.sqrt(random()) * 0.97, random() * 360)
    const sources = SOURCES.filter((_, at) => at === 0 || random() < (at === 1 ? 0.45 : 0.08))
    const phone = random() < 0.9 ? `${DIAL[search.place.country ?? ''] ?? '+44 20'} ${String(5550 + (index % 40)).padStart(4, '0')} ${String(Math.floor(random() * 9000) + 1000)}` : null
    const directoryEmail = random() < 0.18
    const outcome = random()
    const crawl: Lead['crawl_status'] = !hasWebsite || search.params.crawl === false ? null : outcome < 0.8 ? 'ok' : outcome < 0.88 ? 'blocked' : outcome < 0.93 ? 'robots' : 'error'
    const verified = (): Partial<Contact> & { verified_by?: string } => {
      if (!search.params.verify && !search.params.only_verified) return {}
      const roll = random()
      const verification = roll < 0.78 ? 'ok' : roll < 0.92 ? 'catch_all' : roll < 0.97 ? 'invalid' : 'unknown'
      return { verification, mx: verification !== 'invalid', verified_at: new Date(crawledAt + 5_000).toISOString(), verified_by: 'millionverifier' }
    }
    const inbox = `${INBOXES[Math.floor(random() * INBOXES.length)]}@${domain}`
    const emails = directoryEmail ? [contact(inbox, 'overture', lakeAt, { kind: 'generic', ...verified() })] : []
    const siteEmails: Contact[] = []
    if (crawl === 'ok' && random() < 0.62) {
      const page = `https://www.${domain}/contact`
      if (directoryEmail) siteEmails.push(contact(inbox, 'site_crawl', crawledAt, { kind: 'generic', page, confirmed: true }))
      else siteEmails.push(contact(inbox, 'site_crawl', crawledAt, { kind: 'generic', page, ...verified() }))
      if (search.params.include_personal && random() < 0.3) {
        siteEmails.push(contact(`${PEOPLE[Math.floor(random() * PEOPLE.length)]}@${domain}`, 'site_crawl', crawledAt, { kind: 'personal', page: `https://www.${domain}/team`, ...verified() }))
      }
    }
    const phones = phone ? sources.slice(0, 2).map((source, at) => contact(phone, source, lakeAt - at * 864e5)) : []
    out.push({
      crawl,
      siteEmails,
      lead: {
        id: `lead_${search.id.slice(5)}_${String(index).padStart(5, '0')}`,
        search_id: search.id,
        place_key: `pk_${slug(name)}`,
        list_ids: [],
        pushed_to: [],
        name,
        category,
        address: `${Math.floor(random() * 240) + 1} ${FIRST[(index * 3) % FIRST.length]} ${SECOND[(index * 5) % 16]}`,
        locality: SUBURBS[Math.floor(random() * SUBURBS.length)],
        postcode: String(2000 + Math.floor(random() * 250)),
        region: search.place.name.split(',')[0],
        country: search.place.country,
        lat,
        lng,
        website: hasWebsite ? `https://www.${domain}/` : null,
        domain: hasWebsite ? domain : null,
        phones,
        emails,
        socials: random() < 0.3 ? [`https://social.example/${slug(name)}`] : [],
        confidence: Math.round((0.99 - 0.39 * (index / Math.max(1, total))) * 1000) / 1000,
        sources: sources.map((source, at) => ({ source, source_id: `${source.slice(0, 2)}_${index.toString(36)}${at}`, fetched_at: new Date(lakeAt - at * 864e5).toISOString() })),
        data_tags: [],
        crawl_status: null,
        icp_score: null,
        icp_reasons: [],
        icp_signals: null,
        outreach_angle: null,
        outreach_opener: null,
        created_at: new Date(search.createdAt + DISCOVER_MS).toISOString(),
      },
    })
  }
  return out
}

function newSearch(orgId: string, userId: string, params: SearchRequest, createdAt: number, forced?: { total?: number; id?: string }): MockSearch {
  const place = placeFor(params.region)
  const available = forced?.total ?? candidatesIn(params.categories ?? [], place.lat, place.lng, params.radius_km ?? null)
  const total = Math.min(params.limit ?? Infinity, available)
  const id = forced?.id ?? nextId('srch')
  const search: MockSearch = {
    id, orgId, userId, params, place, createdAt, found: Math.round(available * 1.13), leads: [], emailsAt: [0],
    crawlMs: params.crawl === false ? 0 : Math.min(18_000, Math.max(6_000, total * 120)),
    reserved: 0, settled: false, removed: new Set(),
  }
  search.leads = buildLeads(search, total)
  let withEmail = search.leads.filter((entry) => entry.lead.emails.length > 0).length
  search.emailsAt = [withEmail]
  for (const entry of search.leads) {
    if (entry.lead.emails.length === 0 && entry.siteEmails.length > 0) withEmail += 1
    search.emailsAt.push(withEmail)
  }
  return search
}

/* The clock. */

interface Moment {
  status: SearchStatus
  stage: string
  /** How many leads have had their website read. */
  crawled: number
  discovered: boolean
  endedAt: number | null
}

function momentOf(search: MockSearch, now: number): Moment {
  const total = search.leads.length
  if (search.failure) return { status: 'failed', stage: 'failed', crawled: 0, discovered: false, endedAt: search.createdAt + 2_000 }
  const naturalEnd = search.createdAt + DISCOVER_MS + (total === 0 ? 500 : search.crawlMs + FINISH_MS)
  const cancel = search.cancel && search.cancel.at < naturalEnd ? search.cancel : undefined
  const at = Math.min(now, cancel?.at ?? Infinity)
  const elapsed = at - search.createdAt
  const discovered = elapsed >= DISCOVER_MS
  const crawled = !discovered ? 0 : search.crawlMs === 0 ? total : Math.min(total, Math.floor((total * (elapsed - DISCOVER_MS)) / search.crawlMs))

  if (cancel && now >= cancel.at) {
    const queued = cancel.at - search.createdAt < QUEUE_MS
    if (queued) return { status: 'cancelled', stage: 'cancelled', crawled: 0, discovered: false, endedAt: cancel.at }
    if (now < cancel.at + CANCEL_MS) return { status: 'cancelling', stage: discovered ? 'crawling' : 'discovering', crawled, discovered, endedAt: null }
    const kept = cancel.keep && discovered
    return { status: kept ? 'partial' : 'cancelled', stage: kept ? 'done' : 'cancelled', crawled, discovered: kept, endedAt: cancel.at + CANCEL_MS }
  }
  if (elapsed < QUEUE_MS) return { status: 'queued', stage: 'queued', crawled: 0, discovered: false, endedAt: null }
  if (!discovered) return { status: 'running', stage: 'discovering', crawled: 0, discovered: false, endedAt: null }
  if (now >= naturalEnd) return { status: search.errorCode ? 'partial' : 'done', stage: 'done', crawled: total, discovered: true, endedAt: naturalEnd }
  return { status: 'running', stage: crawled < total ? 'crawling' : 'finishing', crawled, discovered: true, endedAt: null }
}

function visibleLead(search: MockSearch, index: number, crawled: number): Lead {
  const entry = search.leads[index]
  if (index >= crawled) return entry.lead
  const confirmedPhone = entry.crawl === 'ok' && index % 3 === 0
  return {
    ...entry.lead,
    crawl_status: entry.crawl,
    emails: [...entry.lead.emails.map((email) => (entry.siteEmails.some((site) => site.value === email.value) ? { ...email, confirmed: true } : email)), ...entry.siteEmails.filter((site) => !entry.lead.emails.some((email) => email.value === site.value))],
    phones: confirmedPhone ? entry.lead.phones.map((phone) => ({ ...phone, confirmed: true })) : entry.lead.phones,
  }
}

function leadsAt(search: MockSearch, moment: Moment): Lead[] {
  if (!moment.discovered) return []
  const out: Lead[] = []
  for (let index = 0; index < search.leads.length; index += 1) {
    if (!search.removed.has(search.leads[index].lead.id)) out.push(visibleLead(search, index, moment.crawled))
  }
  return out
}

function progressOf(search: MockSearch, moment: Moment): SearchProgress {
  const total = search.leads.length
  const sites = search.leads.filter((entry) => entry.lead.website).length
  const sitesRead = moment.crawled === total ? sites : search.leads.slice(0, moment.crawled).filter((entry) => entry.lead.website).length
  const crawling = search.params.crawl !== false
  const messages: Record<string, string> = {
    queued: 'Queued.', discovering: 'Looking up businesses...', crawling: `Crawling ${sites} websites (0 already cached)...`,
    finishing: 'Finishing...', done: 'Done.', failed: 'Failed.', cancelled: 'Cancelled.',
  }
  return {
    stage: moment.stage,
    message: messages[moment.stage] ?? '',
    discovered: moment.discovered ? search.found : null,
    leads: moment.discovered ? total - search.removed.size : null,
    with_website: moment.discovered ? sites : null,
    with_email: moment.discovered ? search.emailsAt[moment.crawled] : null,
    with_phone: moment.discovered ? search.leads.filter((entry) => entry.lead.phones.length > 0).length : null,
    crawl_total: moment.discovered && crawling ? sites : null,
    crawl_done: moment.discovered && crawling ? sitesRead : null,
    crawl_cached: moment.discovered && crawling ? 0 : null,
    verify_total: null, verify_done: null, score_total: null, score_done: null,
  }
}

function summaryOf(search: MockSearch, moment: Moment): SearchSummary {
  const leads = leadsAt(search, moment)
  const statuses: Record<string, number> = {}
  for (const lead of leads) if (lead.crawl_status) statuses[lead.crawl_status] = (statuses[lead.crawl_status] ?? 0) + 1
  const bySource: Record<string, number> = {}
  for (const lead of leads) for (const { source } of lead.sources) bySource[source] = (bySource[source] ?? 0) + 1
  const emailed = leads.filter((lead) => lead.emails.length > 0)
  return {
    region: search.place.name, categories: (search.params.categories ?? []).map(labelFor), found: search.found, after_dedupe: leads.length,
    with_website: leads.filter((lead) => lead.website).length, with_phone: leads.filter((lead) => lead.phones.length > 0).length, with_email: emailed.length,
    phones_before_crawl: leads.filter((lead) => lead.phones.length > 0).length, emails_before_crawl: search.emailsAt[0], crawl_statuses: statuses,
    scored: 0, openers: 0, ai_failed: 0, ai_cost_usd: 0,
    verified: emailed.filter((lead) => lead.emails.some((email) => email.verification === 'ok')).length, verified_cached: 0, verify_failed: 0,
    by_source: bySource, emails_found: 0, verify_skipped_budget: 0, provider_usage: [],
  }
}

/** Settles the reservation the first time a search is seen to have ended. */
function settle(search: MockSearch, moment: Moment): number | null {
  if (moment.endedAt === null) return null
  const kept = moment.status === 'done' || moment.status === 'partial' ? search.leads.length - 0 : 0
  const spent = kept * COSTS.per_lead
  if (!search.settled) {
    search.settled = true
    adjustBalance(search.orgId, search.reserved - spent)
  }
  return spent
}

function view(search: MockSearch, now = Date.now()): Search {
  const moment = momentOf(search, now)
  const spent = settle(search, moment)
  const ended = moment.endedAt !== null
  const kept = moment.status === 'done' || moment.status === 'partial'
  const params = { ...search.params }
  delete params.budget
  return {
    id: search.id,
    status: moment.status,
    partial: moment.status === 'partial',
    name: search.params.name ?? null,
    params,
    created_by: { type: 'user', id: search.userId },
    created_at: new Date(search.createdAt).toISOString(),
    started_at: now - search.createdAt >= QUEUE_MS ? new Date(search.createdAt + QUEUE_MS).toISOString() : null,
    finished_at: ended ? new Date(moment.endedAt!).toISOString() : null,
    region: now - search.createdAt >= 1_400 || ended
      ? { name: search.place.name, lat: search.place.lat, lng: search.place.lng, radius_km: search.params.radius_km ?? null, bbox: search.place.bbox }
      : null,
    progress: progressOf(search, moment),
    summary: ended && kept ? summaryOf(search, moment) : null,
    error: search.failure?.message ?? null,
    error_code: search.failure?.code ?? (moment.status === 'partial' ? (search.cancel ? 'cancelled' : (search.errorCode ?? null)) : null),
    suggestions: [],
    credits: {
      reserved: ended ? 0 : search.reserved,
      claimed: moment.discovered ? Math.min(search.reserved, search.leads.length * COSTS.per_lead) : 0,
      spent,
      breakdown: ended && kept ? [{ metric: 'lead', units: search.leads.length, unit_cost: COSTS.per_lead, credits: spent ?? 0 }] : null,
    },
  }
}

/* Stored events, as the stream replays them. */
/** `plan.region` names the sides of the box; the Search gives them as four numbers. */
const boxOf = ([west, south, east, north]: number[]) => ({ west, south, east, north })

export function eventsOf(search: MockSearch, now = Date.now()): SearchStatusEvent[] {
  const moment = momentOf(search, now)
  const events: SearchStatusEvent[] = []
  const stopAt = Math.min(now, search.cancel?.at ?? Infinity, moment.endedAt ?? Infinity)
  const add = (offset: number, stage: string, type: string, message: string, data: Record<string, unknown> = {}, force = false) => {
    const at = search.createdAt + offset
    if (!force && at > stopAt) return
    events.push({ seq: events.length + 1, at: new Date(Math.min(at, now)).toISOString(), stage, message, type, data })
  }
  if (search.failure) {
    add(1_000, 'discovering', 'search.started', 'Search started.')
    if (now >= search.createdAt + 2_000) add(2_000, 'failed', 'search.finished', search.failure.message, { status: 'failed' }, true)
    return events
  }
  const total = search.leads.length
  const sites = search.leads.filter((entry) => entry.lead.website).length
  add(1_000, 'discovering', 'search.started', 'Search started.')
  add(1_400, 'discovering', 'plan.region', `Region: ${search.place.name}`, { name: search.place.name, lat: search.place.lat, lng: search.place.lng, bbox: boxOf(search.place.bbox), countries: [] })
  add(1_800, 'discovering', 'plan.categories', `Categories: ${(search.params.categories ?? []).map(labelFor).join(', ')}`, { categories: search.params.categories })
  add(2_200, 'discovering', 'plan.sources', `Using ${SOURCES.length} sources.`, { used: SOURCES, skipped: [] })
  add(DISCOVER_MS, 'discovering', 'discover.completed', `Found ${search.found} listings, ${total} after merging duplicates.`, { found: search.found, leads: total, by_source: { overture: search.found } })
  if (total > 0 && search.crawlMs > 0) {
    add(DISCOVER_MS, 'crawling', 'stage.started', `Crawling ${sites} websites (0 already cached)...`, { stage: 'crawl', total: sites, cached: 0 })
    for (let offset = 2_000; offset < search.crawlMs; offset += 2_000) {
      const done = Math.floor((sites * offset) / search.crawlMs)
      add(DISCOVER_MS + offset, 'crawling', 'stage.progress', `crawled ${done}/${sites}`, { stage: 'crawl', done, total: sites, failed: 0 })
    }
    add(DISCOVER_MS + search.crawlMs, 'crawling', 'stage.completed', `Crawled ${sites} websites.`, { stage: 'crawl', counts: { done: sites } })
  }
  if (search.cancel && now >= search.cancel.at) add(search.cancel.at - search.createdAt, moment.stage, 'search.cancelling', 'Stopping the search.', { keep_results: search.cancel.keep }, true)
  if (moment.endedAt !== null) {
    add(moment.endedAt - search.createdAt, moment.stage, 'search.finished', moment.status === 'cancelled' ? 'Search stopped.' : `Finished with ${total} businesses.`, { status: moment.status }, true)
  }
  return events
}

/* Seeded history for the demo organisation, so the big table can be walked at once. */
function seed(orgId: string, userId: string) {
  if (world.seeded.has(orgId)) return
  world.seeded.add(orgId)
  const day = 864e5
  const big = newSearch(orgId, userId, { categories: ['dentist'], region: 'Sydney, New South Wales, Australia', radius_km: 25, limit: null, crawl: true, include_personal: false, verify: true, only_verified: false }, Date.now() - day, { total: 1640, id: 'srch_01JMOCKSYDNEYDENTISTS' })
  const partial = newSearch(orgId, userId, { categories: ['plumber', 'electrician'], region: 'Leeds, West Yorkshire, England, United Kingdom', radius_km: 8, limit: 200, crawl: true, include_personal: false, verify: false, only_verified: false }, Date.now() - 3 * day, { total: 84, id: 'srch_01JMOCKLEEDSTRADES00' })
  partial.errorCode = 'deadline'
  const failed = newSearch(orgId, userId, { categories: ['law_firm'], region: 'Dublin, County Dublin, Ireland', radius_km: 5, limit: 50, crawl: true }, Date.now() - 5 * day, { total: 0, id: 'srch_01JMOCKDUBLINLAW0000' })
  failed.failure = { code: 'internal', message: 'The search stopped because of a fault on our side.' }
  for (const search of [big, partial, failed]) {
    search.settled = true
    world.searches.set(search.id, search)
  }
}

const mine = (orgId: string) => [...world.searches.values()].filter((search) => search.orgId === orgId).sort((a, b) => b.createdAt - a.createdAt)

function find(caller: Caller, id: string): MockSearch {
  ensure(caller)
  const search = world.searches.get(id)
  if (!search || search.orgId !== caller.orgId) throw new MockError(404, 'not_found', 'Not found.')
  return search
}

export interface Caller {
  orgId: string
  userId: string
  demo: boolean
}

const ensure = (caller: Caller) => {
  if (caller.demo) seed(caller.orgId, caller.userId)
}

function validate(body: SearchRequest) {
  const fields: Record<string, string> = {}
  if (!Array.isArray(body.categories) || body.categories.length === 0) fields.categories = 'Choose at least one kind of business.'
  else if (body.categories.length > 5) fields.categories = 'Choose at most five kinds of business.'
  if (typeof body.region !== 'string' || !body.region.trim()) fields.region = 'Choose a place.'
  if (body.radius_km !== null && body.radius_km !== undefined && !(body.radius_km > 0 && body.radius_km <= 100)) fields.radius_km = 'The radius must be between 1 and 100 km.'
  if (body.limit !== null && body.limit !== undefined && !(Number.isInteger(body.limit) && body.limit >= 1)) fields.limit = 'Must be a whole number of at least 1.'
  if (Object.keys(fields).length) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', fields)
  const unknown = body.categories!.filter((id) => !categoryExists(id))
  if (unknown.length) throw new MockError(422, 'unknown_category', `Unknown category: ${unknown.join(', ')}.`, undefined, undefined, { suggestions: [] })
}

export function estimate(caller: Caller, body: SearchRequest): Estimate {
  validate(body)
  const place = placeFor(body.region)
  const total = candidatesIn(body.categories!, place.lat, place.lng, body.radius_km ?? null)
  const wanted = Math.min(body.limit ?? Infinity, total)
  const verifying = Boolean(body.verify || body.only_verified)
  const unit = COSTS.per_lead + (verifying ? COSTS.per_verified_email : 0)
  const balance = balanceOf(caller.orgId)
  const random = rng(`${body.region}:${body.categories!.join(',')}:${body.radius_km}`)
  const points: [number, number][] = []
  for (let index = 0; index < Math.min(500, total); index += 1) points.push(destination([place.lng, place.lat], (body.radius_km ?? 20) * Math.sqrt(random()) * 0.97, random() * 360))
  const breakdown = [{ metric: 'lead', unit_cost: COSTS.per_lead }]
  if (verifying) breakdown.push({ metric: 'verified_email', unit_cost: COSTS.per_verified_email })
  return {
    region: { name: place.name, lat: place.lat, lng: place.lng, bbox: place.bbox },
    categories: body.categories!.map((id) => ({ id, label: labelFor(id) })),
    candidates: { total, by_source: { overture: total }, exact: true, points },
    expected_leads: { low: Math.round(total * 0.8), high: total },
    cost: { unit, max: wanted * unit, breakdown },
    provider_calls: [],
    balance,
    affordable_leads: Math.floor(balance / unit),
    warnings: wanted * unit > balance ? [`Balance covers ${Math.floor(balance / unit)} of up to ${total} leads.`] : [],
  }
}

/** Same key and body: the first answer again. Same key, another body: refused (api-v2.md §3). */
function replay<T>(caller: Caller, route: string, key: string | null, body: unknown, run: () => T): T {
  if (!key) return run()
  const slot = `${caller.orgId}:${route}:${key}`
  const text = canonicalJson(body)
  const stored = world.idempotent.get(slot)
  if (stored) {
    if (stored.body !== text) throw new MockError(422, 'idempotency_key_reuse', 'That Idempotency-Key was used for a different request.')
    return stored.response as T
  }
  const response = run()
  world.idempotent.set(slot, { body: text, response })
  return response
}

export function submit(caller: Caller, body: SearchRequest, key: string | null): Search {
  return replay(caller, 'POST /searches', key, body, () => {
    validate(body)
    const quote = estimate(caller, body)
    const affordable = quote.affordable_leads ?? 0
    if (affordable < 1) {
      throw new MockError(402, 'insufficient_credits', `Not enough credits: one lead in this search costs ${quote.cost.unit} and the balance is ${quote.balance}.`, undefined, undefined, { balance: quote.balance, needed: quote.cost.unit })
    }
    // As the API: the limit is lowered to what the balance pays for.
    const limit = Math.min(body.limit ?? Infinity, affordable)
    const search = newSearch(caller.orgId, caller.userId, { ...body, limit: Number.isFinite(limit) ? limit : null }, Date.now())
    search.reserved = search.leads.length * quote.cost.unit
    adjustBalance(caller.orgId, -search.reserved)
    world.searches.set(search.id, search)
    return view(search)
  })
}

export function searches(caller: Caller, query: URLSearchParams): Page<Search> {
  ensure(caller)
  const limit = Math.min(100, Math.max(1, Number(query.get('limit') ?? 20)))
  const wanted = query.get('status')?.split(',')
  const all = mine(caller.orgId).map((search) => view(search)).filter((search) => !wanted || wanted.includes(search.status))
  const offset = Number(query.get('cursor') ?? 0) || 0
  const data = all.slice(offset, offset + limit)
  const page: Page<Search> = { data, next_cursor: offset + limit < all.length ? String(offset + limit) : null }
  if (query.get('include_total') === 'true') page.total = all.length
  return page
}

export const search = (caller: Caller, id: string) => view(find(caller, id))

export const reservedFor = (caller: Caller) => mine(caller.orgId).reduce((sum, entry) => sum + view(entry).credits.reserved, 0)

export function cancel(caller: Caller, id: string, keep: boolean): Search {
  const found = find(caller, id)
  const now = Date.now()
  if (momentOf(found, now).endedAt !== null) throw new MockError(409, 'search_not_cancellable', 'This search has already ended.')
  found.cancel ??= { at: now, keep }
  return view(found, now)
}

/** What the stream sends at one instant: events after `after`, the progress snapshot, and the end. */
export function streamTick(caller: Caller, id: string, after: number) {
  const found = find(caller, id)
  const now = Date.now()
  const current = view(found, now)
  const { reserved, claimed } = current.credits
  return {
    statuses: eventsOf(found, now).filter((event) => event.seq > after),
    progress: { ...current.progress, credits: { reserved, claimed } },
    end: momentOf(found, now).endedAt !== null ? current : null,
  }
}

/* Leads. */

const hasVerification = (lead: Lead, wanted: string[]) =>
  lead.emails.some((email) => wanted.includes(email.verification ?? 'unverified') || (wanted.includes('unverified') && !email.verification))

function matches(lead: Lead, filter: LeadFilter): boolean {
  if (filter.search_id && lead.search_id !== filter.search_id) return false
  if (filter.list_id && !lead.list_ids.includes(filter.list_id)) return false
  if (filter.q) {
    const q = filter.q.toLowerCase()
    if (!lead.name.toLowerCase().includes(q) && !(lead.domain ?? '').includes(q)) return false
  }
  if (typeof filter.has_email === 'boolean' && lead.emails.length > 0 !== filter.has_email) return false
  if (typeof filter.has_phone === 'boolean' && lead.phones.length > 0 !== filter.has_phone) return false
  if (typeof filter.has_website === 'boolean' && Boolean(lead.website) !== filter.has_website) return false
  if (typeof filter.verified === 'boolean' && lead.emails.some((email) => email.verification === 'ok') !== filter.verified) return false
  if (filter.verification && !hasVerification(lead, filter.verification.split(','))) return false
  if (filter.email_kind && !lead.emails.some((email) => email.kind === filter.email_kind)) return false
  if (filter.category && !filter.category.split(',').includes(lead.category ?? '')) return false
  if (filter.country && lead.country !== filter.country) return false
  if (filter.locality && (lead.locality ?? '').toLowerCase() !== filter.locality.toLowerCase()) return false
  if (filter.source && !lead.sources.some((entry) => entry.source === filter.source) && !lead.emails.some((email) => email.source === filter.source)) return false
  if (filter.crawl_status && lead.crawl_status !== filter.crawl_status) return false
  if (typeof filter.min_score === 'number' && (lead.icp_score ?? -1) < filter.min_score) return false
  if (typeof filter.max_score === 'number' && (lead.icp_score ?? 101) > filter.max_score) return false
  if (filter.pushed_to && (filter.pushed_to === 'none' ? lead.pushed_to.length > 0 : !lead.pushed_to.includes(filter.pushed_to))) return false
  return true
}

function sorted(leads: Lead[], sort: string | null): Lead[] {
  if (!sort) return leads
  const descending = sort.startsWith('-')
  const key = descending ? sort.slice(1) : sort
  const value = (lead: Lead): string | number =>
    key === 'name' ? lead.name.toLowerCase() : key === 'created_at' ? lead.created_at : key === 'score' ? (lead.icp_score ?? -1) : lead.confidence
  return [...leads].sort((a, b) => {
    const [x, y] = [value(a), value(b)]
    const order = x < y ? -1 : x > y ? 1 : a.id < b.id ? -1 : 1
    return descending ? -order : order
  })
}

function orgLeads(caller: Caller, scope?: string): { leads: Lead[]; complete: boolean } {
  ensure(caller)
  if (scope) {
    const found = find(caller, scope)
    const moment = momentOf(found, Date.now())
    if (!moment.discovered && moment.endedAt === null) throw new MockError(409, 'search_not_ready', 'This search has not found any businesses yet.', undefined, undefined, { status: moment.status })
    return { leads: leadsAt(found, moment), complete: moment.endedAt !== null }
  }
  const now = Date.now()
  return { leads: mine(caller.orgId).flatMap((entry) => leadsAt(entry, momentOf(entry, now))), complete: true }
}

export function leads(caller: Caller, query: URLSearchParams, scope?: string): LeadsPage {
  const { filter, sort } = viewFromQuery(query)
  const { leads: all, complete } = orgLeads(caller, scope)
  const matched = sorted(all.filter((lead) => matches(lead, filter)), sort ?? (scope ? null : '-created_at'))
  const limit = Math.min(200, Math.max(1, Number(query.get('limit') ?? 50)))
  // A cursor is only valid with the filters and sort it was issued for.
  const stamp = viewKey({ filter, sort })
  let offset = 0
  const cursor = query.get('cursor')
  if (cursor) {
    const [at, issuedFor] = Buffer.from(cursor, 'base64url').toString().split('|')
    if (issuedFor !== stamp) throw new MockError(422, 'validation_failed', 'That cursor belongs to a different filter or sort.', { cursor: 'not valid for these filters' })
    offset = Number(at) || 0
  }
  const next = offset + limit < matched.length ? Buffer.from(`${offset + limit}|${stamp}`).toString('base64url') : null
  const page: LeadsPage = { data: matched.slice(offset, offset + limit), next_cursor: next }
  if (scope) page.complete = complete
  if (query.get('include_total') === 'true') page.total = matched.length
  return page
}

export function lead(caller: Caller, id: string): LeadDetail {
  const found = orgLeads(caller).leads.find((entry) => entry.id === id)
  if (!found) throw new MockError(404, 'not_found', 'Not found.')
  const owner = world.searches.get(found.search_id)!
  return { ...found, activity: { searches: [{ id: owner.id, name: owner.params.name ?? null, created_at: new Date(owner.createdAt).toISOString() }], lists: [], pushes: [] } }
}

/** POST /exports takes a whole search or list too; POST /leads/bulk takes ids or a filter only. */
function resolve(caller: Caller, selection: ExportSelection): Lead[] {
  if (selection.ids) {
    const wanted = new Set(selection.ids)
    return orgLeads(caller).leads.filter((entry) => wanted.has(entry.id))
  }
  if (selection.search_id) return orgLeads(caller, selection.search_id).leads
  if (selection.list_id) return []
  const filter = selection.filter ?? {}
  const excluded = new Set(selection.exclude_ids ?? [])
  return orgLeads(caller, filter.search_id ?? undefined).leads.filter((entry) => matches(entry, filter) && !excluded.has(entry.id))
}

/** The leads a selection names, for the integrations fixtures (lib/mock/integrations.ts). */
export const selectedLeads = resolve

export function bulk(caller: Caller, body: Partial<BulkAction>, key: string | null) {
  return replay(caller, 'POST /leads/bulk', key, body, () => {
    if (!body.selection || !['suppress', 'delete'].includes(body.action ?? '')) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { action: 'not supported by the mock' })
    if ('search_id' in body.selection || 'list_id' in body.selection) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { 'selection.search_id': 'Extra inputs are not permitted' })
    const matched = resolve(caller, body.selection)
    if (matched.length > 10_000) throw new MockError(422, 'selection_too_large', 'More than 10,000 businesses match.')
    for (const entry of matched) world.searches.get(entry.search_id)?.removed.add(entry.id)
    return { matched: matched.length, affected: matched.length }
  })
}

/* Exports: queued, running, done, by the clock. */

function exportView(entry: MockExport): ExportJob {
  const age = Date.now() - entry.createdAt
  const status = age < 500 ? 'queued' : age < 1_800 ? 'running' : 'done'
  const done = status === 'done'
  return {
    ...entry.job, status,
    row_count: done ? entry.rows.length : null,
    size_bytes: done ? entry.rows.length * 180 : null,
    finished_at: done ? new Date(entry.createdAt + 1_800).toISOString() : null,
    expires_at: done ? new Date(entry.createdAt + 7 * 864e5).toISOString() : null,
  }
}

export function createExport(caller: Caller, body: Partial<ExportCreate>, key: string | null): ExportJob {
  return replay(caller, 'POST /exports', key, body, () => {
    if (!body.selection) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { selection: 'required' })
    const format = body.format === 'jsonl' ? 'jsonl' : 'csv'
    const entry: MockExport = {
      orgId: caller.orgId, createdAt: Date.now(), rows: resolve(caller, body.selection),
      job: { id: nextId('exp'), status: 'queued', format, selection: body.selection, columns: body.columns ?? null, row_count: null, size_bytes: null, created_by: { type: 'user', id: caller.userId }, created_at: new Date().toISOString(), finished_at: null, expires_at: null, error: null },
    }
    world.exports.set(entry.job.id, entry)
    return exportView(entry)
  })
}

function findExport(caller: Caller, id: string): MockExport {
  const entry = world.exports.get(id)
  if (!entry || entry.orgId !== caller.orgId) throw new MockError(404, 'not_found', 'Not found.')
  return entry
}

export const getExport = (caller: Caller, id: string) => exportView(findExport(caller, id))

export function exports(caller: Caller, query: URLSearchParams): Page<ExportJob> {
  const searchId = query.get('search_id')
  const all = [...world.exports.values()]
    .filter((entry) => entry.orgId === caller.orgId)
    .filter((entry) => !searchId || JSON.stringify(entry.job.selection).includes(searchId))
    .sort((a, b) => b.createdAt - a.createdAt)
  return { data: all.slice(0, Number(query.get('limit') ?? 20)).map(exportView), next_cursor: null }
}

const COLUMNS: [string, (lead: Lead) => string][] = [
  ['name', (lead) => lead.name],
  ['category', (lead) => lead.category ?? ''],
  ['address', (lead) => lead.address ?? ''],
  ['locality', (lead) => lead.locality ?? ''],
  ['postcode', (lead) => lead.postcode ?? ''],
  ['region', (lead) => lead.region ?? ''],
  ['country', (lead) => lead.country ?? ''],
  ['website', (lead) => lead.website ?? ''],
  ['phone', (lead) => lead.phones[0]?.value ?? ''],
  ['phone_source', (lead) => lead.phones[0]?.source ?? ''],
  ['email', (lead) => lead.emails[0]?.value ?? ''],
  ['email_source', (lead) => lead.emails[0]?.source ?? ''],
  ['email_verification', (lead) => lead.emails[0]?.verification ?? ''],
  ['confidence', (lead) => String(lead.confidence)],
  ['sources', (lead) => lead.sources.map((entry) => entry.source).join(' ')],
  ['data_tags', (lead) => lead.data_tags.join(' ')],
]

/** Quoted, and with a leading apostrophe on cells a spreadsheet would run as a formula. */
const cell = (value: string) => `"${(/^[=+\-@]/.test(value) ? `'${value}` : value).replace(/"/g, '""')}"`

export function download(caller: Caller, id: string): { body: string; type: string; filename: string } {
  const entry = findExport(caller, id)
  const job = exportView(entry)
  if (job.status !== 'done') throw new MockError(409, 'export_not_ready', 'This file is still being prepared.')
  if (job.format === 'jsonl') return { body: entry.rows.map((row) => JSON.stringify(row)).join('\n'), type: 'application/x-ndjson', filename: `prospektor-${id}.jsonl` }
  const columns = COLUMNS.filter(([name]) => !job.columns || job.columns.includes(name))
  const lines = [columns.map(([name]) => name).join(','), ...entry.rows.map((row) => columns.map(([, read]) => cell(read(row))).join(','))]
  return { body: lines.join('\r\n'), type: 'text/csv; charset=utf-8', filename: `prospektor-${id}.csv` }
}
