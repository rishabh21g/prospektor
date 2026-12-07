/* The mock backend's integrations endpoints (PROSPEKTOR_API_MOCK=1): providers, connections, field
   mappings, sends and their records. A send's state is a function of the time since it started,
   as searches are in world.ts. Not the API; close enough to docs/07-api/api-v2.md §13 to walk
   the screens. Invented data only. PROSPEKTOR_MOCK_NO_INTEGRATIONS=1 offers no provider. */

import type { ExportSelection, Lead, Role } from '@/lib/types/api'
import type { Connection, ContactPolicy, Mapping, Provider, PushPreview, SyncItem, SyncRun } from '@/lib/types/integrations'
import * as store from './store'
import { MockError, nextId } from './store'
import { selectedLeads } from './world'

type Final = Extract<SyncItem['status'], 'created' | 'updated' | 'skipped' | 'failed' | 'unknown'>

interface MockItem {
  id: number
  leadId: string | null
  leadName: string
  kind: 'company' | 'contact'
  key: string
  batch: number
  final: Final
  code: string | null
  message: string | null
}

interface MockRun {
  id: string
  orgId: string
  connectionId: string
  createdBy: string
  createdAt: number
  trigger: string
  searchId: string | null
  listId: string | null
  parentId: string | null
  items: MockItem[]
  /** A past send: its records are all settled whatever the clock says. */
  settled: boolean
  /** Stops after this many batches and waits (a quota, or a connection to reconnect). */
  pausedAfter?: { batches: number; code: string; message: string }
  cancelledAt?: number
}

interface OrgState {
  connections: Connection[]
  mappings: Map<string, Mapping[]>
  /** Record keys each connection has already sent: a second send finds them unchanged. */
  sent: Map<string, Set<string>>
  runs: MockRun[]
  idempotent: Map<string, string>
  items: number
}

const holder = globalThis as typeof globalThis & { __pkMockIntegrations?: Map<string, OrgState> }
const orgs = (holder.__pkMockIntegrations ??= new Map())

const DAY = 864e5
const QUEUE_MS = 800
const BATCH_MS = 1200
const BATCH_SIZE = 10
const iso = (at: number) => new Date(at).toISOString()
const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 }

const HUBSPOT: Provider = { name: 'hubspot', label: 'HubSpot', auth_kinds: ['oauth2'], capabilities: ['push'], secret_fields: [], acknowledgement: null }
const APOLLO: Provider = { name: 'apollo', label: 'Apollo', auth_kinds: ['oauth2'], capabilities: ['push'], secret_fields: [], acknowledgement: null }

// Webhook targets: Clay and the generic signed webhook (Zapier, n8n, Make), both on by default.
const CLAY: Provider = { name: 'clay', label: 'Clay', auth_kinds: ['webhook_url'], capabilities: ['push'], secret_fields: [], acknowledgement: null }
const WEBHOOK: Provider = { name: 'webhook', label: 'Webhook', auth_kinds: ['webhook_url'], capabilities: ['push'], secret_fields: [], acknowledgement: null }

/** A connection made by pasting a webhook URL: only its last characters are ever shown again. */
function pasted(caller: Who, provider: string, body: Record<string, unknown>): Connection {
  const secret = (body.secret ?? {}) as Record<string, unknown>
  const url = typeof secret.webhook_url === 'string' ? secret.webhook_url.trim() : ''
  const label = typeof body.label === 'string' ? body.label.trim() : ''
  if (!url.startsWith('https://')) throw new MockError(422, 'invalid_value', 'A webhook URL starts with https://.')
  if (!label) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { label: 'String should have at least 1 character' })
  const at = Date.now()
  return {
    ...connection(caller, at, label, label), provider, auth_kind: 'webhook_url', scopes: [], external_account_id: null, external_account_name: null,
    credentials_hint: url.slice(-4), settings: { contact_policy: 'company_only' },
  }
}
// End of webhook targets.

const offered = (): Provider[] => (['1', 'true', 'yes'].includes((process.env.PROSPEKTOR_MOCK_NO_INTEGRATIONS ?? '').toLowerCase()) ? [] : [HUBSPOT, APOLLO, CLAY, WEBHOOK])

export const SOURCE_FIELDS = [
  'prospektor_id', 'lead_id', 'search_id', 'lead_url', 'name', 'category', 'website', 'domain', 'address', 'locality', 'postcode', 'region',
  'country', 'lat', 'lng', 'primary_phone', 'phones', 'primary_email', 'emails', 'email', 'email_kind', 'email_verification', 'email_source',
  'phone_source', 'socials', 'source', 'confidence', 'icp_score', 'outreach_opener', 'synced_at',
]

const rule = (kind: Mapping['object_kind'], source: string, target: string, own: boolean, label?: string): Omit<Mapping, 'position'> => ({
  object_kind: kind, target_field: target, target_label: label ?? (own ? target.replace(/^prospektor_/, '').replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()) : null),
  target_type: 'string', source_field: source, constant_value: null, transform: 'none', write_policy: own ? 'always' : 'first_push_only',
  create_in_target: own, enabled: true, is_default: true,
})

/** A shortened copy of HubSpot's default mapping (docs/08-integrations/hubspot.md §5). */
export function defaultMappings(): Mapping[] {
  const rows = [
    rule('company', 'prospektor_id', 'prospektor_id', true, 'Prospektor ID'),
    rule('company', 'name', 'name', false),
    rule('company', 'domain', 'domain', false),
    rule('company', 'website', 'website', false),
    rule('company', 'primary_phone', 'phone', false),
    rule('company', 'address', 'address', false),
    rule('company', 'locality', 'city', false),
    rule('company', 'postcode', 'zip', false),
    rule('company', 'country', 'country', false),
    rule('company', 'category', 'prospektor_category', true),
    rule('company', 'primary_email', 'prospektor_primary_email', true),
    rule('company', 'email_verification', 'prospektor_email_verification', true),
    rule('company', 'source', 'prospektor_source', true),
    rule('company', 'icp_score', 'prospektor_score', true),
    rule('company', 'outreach_opener', 'prospektor_opener', true),
    { ...rule('contact', 'email', 'email', false), write_policy: 'always' as const },
    rule('contact', 'name', 'company', false),
    rule('contact', 'primary_phone', 'phone', false),
    rule('contact', 'website', 'website', false),
    rule('contact', 'locality', 'city', false),
    rule('contact', 'email_kind', 'prospektor_email_kind', true),
    rule('contact', 'email_verification', 'prospektor_email_verification', true),
    rule('contact', 'email_source', 'prospektor_email_source', true),
  ]
  return rows.map((row, position) => ({ ...row, position }))
}

interface Who {
  orgId: string
  userId: string
  role: Role
  demo: boolean
}

function who(token: string | undefined): Who {
  const info = store.sessionInfo(token)
  if (!info.org || !info.role) throw new MockError(403, 'no_active_org', 'Choose an organisation first.')
  return { orgId: info.org.id, userId: info.user.id, role: info.role, demo: store.caller(token).demo }
}

function need(caller: Who, role: Role) {
  if (RANK[caller.role] < RANK[role]) throw new MockError(403, 'forbidden', 'Your role cannot do this.')
}

const notFound = () => new MockError(404, 'not_found', 'Not found.')

const SCOPES: Record<string, string[]> = {
  hubspot: ['crm.objects.companies.write', 'crm.objects.contacts.write'],
  apollo: ['accounts_create', 'contacts_create', 'organizations_enrich', 'mixed_people_api_search', 'people_match'],
}

function connection(caller: Who, at: number, label: string, account: string, status: Connection['status'] = 'active', provider = 'hubspot'): Connection {
  return {
    id: nextId('conn'), provider, label, auth_kind: 'oauth2', status, capabilities: ['push'],
    external_account_id: account, external_account_name: label, scopes: SCOPES[provider] ?? [],
    credentials_hint: null, settings: { contact_policy: 'role_contact' }, last_validated_at: iso(at), last_used_at: null,
    last_error_code: status === 'needs_reauth' ? 'auth_expired' : null, last_error_at: status === 'needs_reauth' ? iso(at) : null,
    created_by: caller.userId, created_at: iso(at), disconnected_at: null,
  }
}

const NAMES = ['Harbour Street Dental', 'Kingsway Family Dentistry', 'Old Mill Dental Care', 'Riverside Smiles', 'Station Road Dentists', 'Market Square Dental', 'Hilltop Orthodontics', 'Bayview Dental Studio', 'Orchard Lane Dentistry', 'Foundry Dental Group']

/** A finished send with invented records: `outcomes` lists how many records ended in each state. */
function pastRun(org: OrgState, caller: Who, connectionId: string, at: number, outcomes: Partial<Record<Final, number>>, extra: Partial<MockRun> = {}): MockRun {
  const items: MockItem[] = []
  for (const [final, many] of Object.entries(outcomes) as [Final, number][]) {
    for (let index = 0; index < many; index += 1) {
      org.items += 1
      const kind = index % 3 === 2 ? 'contact' : 'company'
      const name = NAMES[items.length % NAMES.length]
      items.push({
        id: org.items, leadId: null, leadName: name, kind, key: kind === 'contact' ? `info@${name.toLowerCase().replace(/[^a-z]+/g, '')}.example` : `past-${org.items}`,
        batch: Math.floor(items.length / BATCH_SIZE), final,
        code: final === 'failed' ? (index % 2 === 0 ? 'invalid_value' : 'rate_limited') : final === 'skipped' ? (index % 2 === 0 ? 'unchanged' : 'suppressed') : null,
        message: final === 'failed' ? (index % 2 === 0 ? 'Property "phone" was not valid: the number has too few digits.' : 'You have reached your secondly limit.') : null,
      })
    }
  }
  return { id: nextId('sync'), orgId: caller.orgId, connectionId, createdBy: caller.userId, createdAt: at, trigger: 'manual', searchId: null, listId: null, parentId: null, items, settled: true, ...extra }
}

function orgState(caller: Who): OrgState {
  const held = orgs.get(caller.orgId)
  if (held) return held
  const org: OrgState = { connections: [], mappings: new Map(), sent: new Map(), runs: [], idempotent: new Map(), items: 0 }
  if (caller.demo && offered().length > 0) {
    const now = Date.now()
    const main = { ...connection(caller, now - 21 * DAY, 'Harbourline CRM', '48211907'), last_used_at: iso(now - 2 * DAY) }
    const sandbox = connection(caller, now - 9 * DAY, 'Harbourline Sandbox', '50117344', 'needs_reauth')
    const apollo = connection(caller, now - 5 * DAY, 'Harbourline Apollo', 'jo@harbourline.example', 'active', 'apollo')
    org.connections.push(main, sandbox, apollo)
    for (const made of org.connections) org.mappings.set(made.id, defaultMappings())
    // Oldest first, so the list (newest first) ends with the plain ones and "Show older" has something to show.
    for (let back = 26; back >= 4; back -= 1) org.runs.push(pastRun(org, caller, main.id, now - back * DAY, { created: 20 + back, updated: back % 5, skipped: back % 3 }))
    org.runs.push(pastRun(org, caller, sandbox.id, now - 3 * DAY, { created: 12 }, { pausedAfter: { batches: 1, code: 'auth_expired', message: 'The token was revoked.' }, settled: false }))
    org.runs.push(pastRun(org, caller, main.id, now - 2 * DAY, { created: 161, updated: 4, skipped: 3, failed: 2, unknown: 1 }))
  }
  orgs.set(caller.orgId, org)
  return org
}

const batchesOf = (run: MockRun) => Math.ceil(run.items.length / BATCH_SIZE)

/** How many batches are sent at `now`, by the clock. */
function batchesDone(run: MockRun, now: number): number {
  const total = batchesOf(run)
  if (run.settled) return total
  if (run.pausedAfter) return Math.min(total, run.pausedAfter.batches)
  const until = Math.min(now, run.cancelledAt ?? now)
  return Math.max(0, Math.min(total, Math.floor((until - run.createdAt - QUEUE_MS) / BATCH_MS)))
}

/** `working` is false for a send that is waiting or was stopped: nothing is in flight then. */
function itemStatus(item: MockItem, done: number, working = false): SyncItem['status'] {
  if (item.final === 'skipped') return 'skipped'
  return item.batch < done ? item.final : working && item.batch === done ? 'sending' : 'pending'
}

const isWorking = (run: MockRun, now: number) => !run.settled && !run.pausedAfter && !run.cancelledAt && now - run.createdAt >= QUEUE_MS

function providerOf(org: OrgState, connectionId: string) {
  return org.connections.find((entry) => entry.id === connectionId)?.provider ?? ''
}

function runView(org: OrgState, run: MockRun, now = Date.now()): SyncRun {
  const total = batchesOf(run)
  const done = batchesDone(run, now)
  const tally = { created: 0, updated: 0, skipped: 0, failed: 0 }
  for (const item of run.items) {
    const status = itemStatus(item, done)
    if (status === 'created' || status === 'updated' || status === 'skipped' || status === 'failed') tally[status] += 1
  }
  const ended = done >= total
  const queued = !run.settled && !run.pausedAfter && now - run.createdAt < QUEUE_MS
  const status: SyncRun['status'] = run.cancelledAt
    ? 'cancelled'
    : run.pausedAfter && !ended
      ? 'paused'
      : queued
        ? 'queued'
        : !ended
          ? 'running'
          : tally.failed > 0 || run.items.some((item) => item.final === 'unknown')
            ? tally.created + tally.updated > 0 ? 'partial' : 'failed'
            : 'succeeded'
  const finishedAt = run.cancelledAt ?? (ended ? run.createdAt + QUEUE_MS + total * BATCH_MS : null)
  return {
    id: run.id, connection_id: run.connectionId, provider: providerOf(org, run.connectionId), kind: 'push', trigger: run.trigger, status,
    search_id: run.searchId, list_id: run.listId, parent_run_id: run.parentId,
    total_items: queued ? 0 : run.items.length, created_count: tally.created, updated_count: tally.updated, unchanged_count: 0,
    skipped_count: tally.skipped, failed_count: tally.failed, batches_total: queued ? 0 : total, batches_done: done, provider_credits: 0,
    error_code: status === 'paused' ? run.pausedAfter!.code : null, error_message: status === 'paused' ? run.pausedAfter!.message : null,
    created_by: run.createdBy, created_at: iso(run.createdAt), started_at: queued ? null : iso(run.createdAt + QUEUE_MS),
    finished_at: finishedAt === null || status === 'paused' ? null : iso(finishedAt),
  }
}

function itemView(run: MockRun, item: MockItem, done: number, now: number): SyncItem {
  const status = itemStatus(item, done, isWorking(run, now))
  const sent = status === 'created' || status === 'updated'
  const externalId = sent ? String(9_000_000 + item.id) : null
  const told = status === 'failed' || status === 'skipped'
  return {
    id: item.id, lead_id: item.leadId, lead_name: item.leadName, record_key: item.key, object_kind: item.kind, object_key: item.key, status,
    external_id: externalId, external_url: externalId ? `https://app.hubspot.com/contacts/48211907/${item.kind === 'company' ? 'company' : 'contact'}/${externalId}` : null,
    error_code: told ? item.code : null, error_message: told ? item.message : null,
    error_detail: status === 'failed' && item.message ? { message: item.message } : null,
    retryable: status === 'failed' ? item.code === 'rate_limited' : null, provider_credits: 0, updated_at: iso(Math.min(now, run.createdAt + QUEUE_MS + (item.batch + 1) * BATCH_MS)),
  }
}

function page<T>(rows: T[], query: URLSearchParams, fallback: number) {
  const limit = Math.min(200, Math.max(1, Number(query.get('limit')) || fallback))
  const from = Number(query.get('cursor')?.replace('mock-', '')) || 0
  return { data: rows.slice(from, from + limit), next_cursor: from + limit < rows.length ? `mock-${from + limit}` : null }
}

const statuses = (query: URLSearchParams) => (query.get('status') ?? '').split(',').filter(Boolean)

function ownConnection(org: OrgState, id: string): Connection {
  const found = org.connections.find((entry) => entry.id === id && entry.status !== 'disconnected')
  if (!found) throw notFound()
  return found
}

function active(found: Connection): Connection {
  if (found.status !== 'active') throw new MockError(409, 'conflict', 'Reconnect this connection first.', undefined, undefined, { status: found.status })
  return found
}

function ownRun(org: OrgState, id: string): MockRun {
  const found = org.runs.find((entry) => entry.id === id)
  if (!found) throw notFound()
  return found
}

interface Planned {
  lead: Lead
  kind: 'company' | 'contact'
  key: string
  email: string | null
}

/** The records a send would hold: a company for each business, and contacts by the policy. */
function plan(leads: Lead[], policy: ContactPolicy): Planned[] {
  return leads.flatMap((lead) => {
    const emails = policy === 'company_only' ? [] : lead.emails.slice(0, policy === 'role_contact' ? 1 : 5)
    return [
      { lead, kind: 'company' as const, key: lead.place_key, email: lead.emails[0]?.value ?? null },
      ...emails.map((email) => ({ lead, kind: 'contact' as const, key: email.value.toLowerCase(), email: email.value })),
    ]
  })
}

function sourceValues({ lead, email }: Planned): Record<string, unknown> {
  const chosen = lead.emails.find((entry) => entry.value === email) ?? lead.emails[0]
  return {
    prospektor_id: lead.place_key, lead_id: lead.id, search_id: lead.search_id, lead_url: `https://prospektor.example/app/leads/${lead.id}`,
    name: lead.name, category: lead.category, website: lead.website, domain: lead.domain, address: lead.address, locality: lead.locality,
    postcode: lead.postcode, region: lead.region, country: lead.country, lat: lead.lat, lng: lead.lng, primary_phone: lead.phones[0]?.value,
    phones: lead.phones.map((phone) => phone.value).join(';'), primary_email: lead.emails[0]?.value, emails: lead.emails.map((entry) => entry.value).join(';'),
    email, email_kind: chosen?.kind, email_verification: chosen?.verification, email_source: chosen?.source, phone_source: lead.phones[0]?.source,
    socials: lead.socials.join(';'), source: lead.sources[0]?.source, confidence: lead.confidence, icp_score: lead.icp_score,
    outreach_opener: lead.outreach_opener, synced_at: new Date().toISOString(),
  }
}

function payload(rules: Mapping[], record: Planned): Record<string, unknown> {
  const values = sourceValues(record)
  const out: Record<string, unknown> = {}
  for (const entry of rules) {
    if (!entry.enabled || entry.object_kind !== record.kind) continue
    const value = entry.source_field ? values[entry.source_field] : entry.constant_value
    if (value !== null && value !== undefined && value !== '') out[entry.target_field] = value
  }
  return out
}

const policyOf = (found: Connection, options?: { contact_policy?: ContactPolicy }): ContactPolicy => options?.contact_policy ?? found.settings.contact_policy ?? 'role_contact'

function preview(org: OrgState, found: Connection, body: { selection?: ExportSelection; limit?: number }, token: string | undefined): PushPreview {
  if (!body.selection) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { selection: 'required' })
  const leads = selectedLeads(store.caller(token), body.selection)
  const sent = org.sent.get(found.id) ?? new Set<string>()
  const records = plan(leads, policyOf(found))
  const fresh = records.filter((record) => !sent.has(`${record.kind}:${record.key}`))
  const unchanged = records.length - fresh.length
  const rules = org.mappings.get(found.id) ?? []
  return {
    total: leads.length, will_send: fresh.length, skipped: unchanged > 0 ? [{ reason: 'unchanged', count: unchanged }] : [],
    records: fresh.slice(0, Math.min(10, Math.max(1, Number(body.limit) || 3))).map((record) => ({ lead_id: record.lead.id, object_kind: record.kind, payload: payload(rules, record) })),
    notices: [],
  }
}

function startRun(caller: Who, org: OrgState, found: Connection, records: Planned[], extra: Partial<MockRun>): MockRun {
  const sent = org.sent.get(found.id) ?? new Set<string>()
  org.sent.set(found.id, sent)
  let batchable = 0
  const items = records.map<MockItem>((record) => {
    org.items += 1
    const key = `${record.kind}:${record.key}`
    const unchanged = sent.has(key) && !extra.parentId
    // Every seventeenth new contact is refused, so a first send has something to send again.
    const refused = !unchanged && !extra.parentId && record.kind === 'contact' && org.items % 17 === 0
    const final: Final = unchanged ? 'skipped' : refused ? 'failed' : sent.has(key) ? 'updated' : 'created'
    if (!refused) sent.add(key)
    const batch = unchanged ? 0 : Math.floor(batchable / BATCH_SIZE)
    if (!unchanged) batchable += 1
    return {
      id: org.items, leadId: record.lead.id, leadName: record.lead.name, kind: record.kind, key: record.key, batch, final,
      code: unchanged ? 'unchanged' : refused ? 'invalid_value' : null,
      message: refused ? `Email address ${record.email} is invalid.` : null,
    }
  })
  const run: MockRun = {
    id: nextId('sync'), orgId: caller.orgId, connectionId: found.id, createdBy: caller.userId, createdAt: Date.now(), trigger: 'manual',
    searchId: null, listId: null, parentId: null, items, settled: false, ...extra,
  }
  org.runs.push(run)
  found.last_used_at = iso(run.createdAt)
  return run
}

/** The same key and body answer with the first send; the same key and another body is refused. */
function replay(org: OrgState, route: string, key: string | null, body: unknown, run: () => MockRun): MockRun {
  if (!key) return run()
  const slot = `${route}:${key}`
  const text = JSON.stringify(body)
  const held = org.idempotent.get(slot)
  if (held) {
    const [runId, sentBody] = JSON.parse(held) as [string, string]
    if (sentBody !== text) throw new MockError(409, 'idempotency_key_reuse', 'This key was used with a different request.')
    return ownRun(org, runId)
  }
  const made = run()
  org.idempotent.set(slot, JSON.stringify([made.id, text]))
  return made
}

export interface Answer {
  status: number
  body?: unknown
  /** A 302 for the browser: the path it is sent to. */
  redirect?: string
}

const ok = (body: unknown, status = 200): Answer => ({ status, body })

function oauthStart(caller: Who, org: OrgState, provider: string, query: URLSearchParams): Answer {
  need(caller, 'admin')
  if (!offered().some((entry) => entry.name === provider)) throw notFound()
  const back = (params: Record<string, string>) => ({ status: 302, redirect: `/app/integrations/${provider}/callback?${new URLSearchParams(params)}` })
  // The mock has no consent page: `mock_error` stands in for what the person did there.
  const refused = query.get('mock_error')
  if (refused) return back({ error: refused })
  const reconnect = query.get('connection_id')
  if (reconnect) {
    const found = ownConnection(org, reconnect)
    Object.assign(found, { status: 'active', last_error_code: null, last_error_at: null, last_validated_at: iso(Date.now()) })
    for (const run of org.runs) {
      if (run.connectionId !== found.id || !run.pausedAfter) continue
      // A reconnect lets the sends that waited for it carry on from the batch they stopped at.
      run.createdAt = Date.now() - QUEUE_MS - run.pausedAfter.batches * BATCH_MS
      delete run.pausedAfter
    }
    return back({ connection_id: found.id })
  }
  const account = '61204418'
  let found = org.connections.find((entry) => entry.provider === provider && entry.external_account_id === account && entry.status !== 'disconnected')
  if (!found) {
    found = connection(caller, Date.now(), provider === 'apollo' ? 'Acme Apollo' : 'Acme CRM', account, 'active', provider)
    org.connections.push(found)
    org.mappings.set(found.id, defaultMappings())
  }
  return back({ connection_id: found.id })
}

const KEY_SOURCES = new Set(['prospektor_id', 'email'])

function checkMappings(sent: unknown): Mapping[] {
  const refuse = (why: string) => new MockError(422, 'validation_failed', 'Check the highlighted fields.', { mappings: why })
  if (!Array.isArray(sent)) throw refuse('required')
  const seen = new Set<string>()
  for (const entry of sent as Mapping[]) {
    if (entry.source_field && !SOURCE_FIELDS.includes(entry.source_field)) throw refuse(`${entry.target_field}: '${entry.source_field}' is not a Prospektor field.`)
    const slot = `${entry.object_kind}:${entry.target_field}`
    if (seen.has(slot)) throw refuse(`${entry.target_field} is mapped twice for a ${entry.object_kind}.`)
    seen.add(slot)
    if (entry.source_field && KEY_SOURCES.has(entry.source_field) && entry.target_field === entry.source_field && !entry.enabled) {
      throw refuse(`${entry.target_field} is how records are matched; it cannot be switched off.`)
    }
  }
  return (sent as Mapping[]).map((entry, position) => ({ ...entry, is_default: false, position }))
}

/** One of the caller's connections, for the sources a connection is linked to. */
export function connectionOf(token: string | undefined, id: string): Connection | undefined {
  if (offered().length === 0) return undefined
  return orgState(who(token)).connections.find((entry) => entry.id === id)
}

/** Answers an integrations route, or returns null for the route to try elsewhere. */
export function handle(method: string, path: string, body: Record<string, unknown>, query: URLSearchParams, token: string | undefined, key: string | null = null): Answer | null {
  const [group, id, action, last] = path.split('/')
  if (!['integrations', 'connections', 'sync-runs'].includes(group)) return null
  const caller = who(token)
  const org = orgState(caller)
  const route = `${method} ${group}${id ? '/:id' : ''}${action ? `/${action}` : ''}${last ? `/${last}` : ''}`

  switch (route) {
    case 'GET integrations':
      return ok({ data: offered() })
    case 'GET integrations/:id/oauth/start':
      return oauthStart(caller, org, id, query)

    case 'GET connections':
      return ok({ data: offered().length > 0 ? org.connections.filter((entry) => entry.status !== 'disconnected') : [] })
    case 'GET connections/:id':
      return ok(ownConnection(org, id))
    case 'POST connections': {
      // Webhook targets only: an OAuth tool is connected through its consent page.
      need(caller, 'admin')
      const provider = typeof body.provider === 'string' ? body.provider : ''
      if (!offered().some((entry) => entry.name === provider && entry.auth_kinds.includes('webhook_url'))) throw notFound()
      const made = pasted(caller, provider, body)
      org.connections.unshift(made)
      return ok(made, 201)
    }
    case 'PATCH connections/:id': {
      need(caller, 'admin')
      const found = ownConnection(org, id)
      const label = typeof body.label === 'string' ? body.label.trim() : null
      if (body.label !== undefined && !label) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { label: 'String should have at least 1 character' })
      if (label) found.label = label
      const policy = (body.settings as { contact_policy?: ContactPolicy } | undefined)?.contact_policy
      if (policy) found.settings = { ...found.settings, contact_policy: policy }
      return ok(found)
    }
    case 'DELETE connections/:id': {
      need(caller, 'admin')
      const found = ownConnection(org, id)
      Object.assign(found, { status: 'disconnected', disconnected_at: iso(Date.now()) })
      org.mappings.delete(id)
      org.sent.delete(id)
      return { status: 204 }
    }
    case 'POST connections/:id/test': {
      need(caller, 'admin')
      const found = ownConnection(org, id)
      const checked_at = iso(Date.now())
      if (found.status !== 'active') return ok({ ok: false, message: 'Reconnect this connection.', checked_at })
      found.last_validated_at = checked_at
      return ok({ ok: true, message: 'Connected.', checked_at })
    }

    case 'GET connections/:id/mappings':
      ownConnection(org, id)
      return ok({ data: org.mappings.get(id) ?? [], source_fields: SOURCE_FIELDS.map((name) => ({ name, label: name.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()) })) })
    case 'PUT connections/:id/mappings': {
      need(caller, 'admin')
      ownConnection(org, id)
      org.mappings.set(id, checkMappings(body.mappings))
      return ok({ data: org.mappings.get(id) })
    }
    case 'POST connections/:id/mappings/reset': {
      need(caller, 'admin')
      ownConnection(org, id)
      org.mappings.set(id, defaultMappings())
      return ok({ data: org.mappings.get(id) })
    }

    case 'POST connections/:id/pushes/preview':
      return ok(preview(org, active(ownConnection(org, id)), body, token))
    case 'POST connections/:id/pushes': {
      const found = active(ownConnection(org, id))
      const selection = body.selection as ExportSelection | undefined
      if (!selection) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { selection: 'required' })
      const run = replay(org, route + id, key, body, () =>
        startRun(caller, org, found, plan(selectedLeads(store.caller(token), selection), policyOf(found, body.options as { contact_policy?: ContactPolicy })), {
          searchId: selection.search_id ?? null,
          listId: selection.list_id ?? null,
        }),
      )
      return ok(runView(org, run), 202)
    }

    case 'GET sync-runs': {
      const wanted = statuses(query)
      const now = Date.now()
      const rows = [...org.runs]
        .reverse()
        .filter((run) => !query.get('connection_id') || run.connectionId === query.get('connection_id'))
        .filter((run) => !query.get('search_id') || run.searchId === query.get('search_id'))
        .filter((run) => !query.get('list_id') || run.listId === query.get('list_id'))
        .map((run) => runView(org, run, now))
        .filter((run) => wanted.length === 0 || wanted.includes(run.status))
      return ok({ ...page(rows, query, 50), total: query.get('include_total') === 'true' ? rows.length : null })
    }
    case 'GET sync-runs/:id':
      return ok(runView(org, ownRun(org, id)))
    case 'GET sync-runs/:id/items': {
      const run = ownRun(org, id)
      const wanted = statuses(query)
      const now = Date.now()
      const done = batchesDone(run, now)
      const rows = run.items
        .map((item) => itemView(run, item, done, now))
        .filter((item) => wanted.length === 0 || wanted.includes(item.status))
        .filter((item) => !query.get('object_kind') || item.object_kind === query.get('object_kind'))
      return ok(page(rows, query, 50))
    }
    case 'POST sync-runs/:id/retry': {
      const run = ownRun(org, id)
      const seen = runView(org, run)
      if (!['succeeded', 'partial', 'failed', 'cancelled'].includes(seen.status)) throw new MockError(409, 'conflict', 'This run has not ended yet.', undefined, undefined, { status: seen.status })
      const found = active(ownConnection(org, run.connectionId))
      const done = batchesDone(run, Date.now())
      const again = run.items.filter((item) => ['failed', 'unknown'].includes(itemStatus(item, done)))
      if (again.length === 0) throw new MockError(409, 'conflict', 'This run has nothing to send again.')
      const child = replay(org, route + id, key, {}, () => {
        const made = startRun(caller, org, found, [], { trigger: 'retry', parentId: run.id })
        made.items = again.map((item, index) => {
          org.items += 1
          return { ...item, id: org.items, batch: Math.floor(index / BATCH_SIZE), final: 'created', code: null, message: null }
        })
        return made
      })
      return ok(runView(org, child), 202)
    }
    case 'POST sync-runs/:id/cancel': {
      const run = ownRun(org, id)
      const seen = runView(org, run)
      if (['succeeded', 'partial', 'failed', 'cancelled'].includes(seen.status)) throw new MockError(409, 'conflict', 'This run has already ended.', undefined, undefined, { status: seen.status })
      run.cancelledAt = Date.now()
      return ok(runView(org, run), 202)
    }
    default:
      throw notFound()
  }
}
