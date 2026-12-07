/* The mock backend's source endpoints (PROSPEKTOR_API_MOCK=1), close enough to
   docs/07-api/api-v2.md §12 to walk the Data sources screen. Not the API: the statement below is a
   placeholder, never the real one, and any key not starting with "bad" is accepted. Apollo takes no
   key: it is linked to an Apollo connection of the integrations mock. A purge is done three seconds
   after it is asked for. Invented data only. */

import type { Role } from '@/lib/types/api'
import type { Source, SourcePurgeState } from '@/lib/types/sources'
import { connectionOf } from './integrations'
import * as store from './store'
import { MockError, nextId } from './store'

export interface Answer {
  status: number
  body?: unknown
}

const VERSION = 'mock-statement-1'
const STATEMENT = [
  'This is the mock backend. The real statement comes from the API and is not reproduced here.',
  'It says what is stored, what the provider does not permit, and whose risk that is.',
  'I have authority to accept this for my organisation, and I accept this risk.',
].join('\n\n')
const PURGE_MS = 3000
const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 }
const CAPS = ['max_calls_per_search', 'max_calls_per_month', 'max_usd_per_search']
const OWN = ['google_places', 'apollo']

interface Held {
  enabled: boolean
  settings: Record<string, number>
  acceptedBy: string | null
  acceptedAt: string | null
  /** Google's key, or the Apollo connection the source is linked to. */
  key: { id: string; hint: string | null; status: 'active' | 'needs_reauth' } | null
  tagged: { values: number; leads: number }
  purge: { id: string; startedAt: number; values: number } | null
}

const holder = globalThis as typeof globalThis & { __pkMockSources?: Map<string, Held> }
const held = (holder.__pkMockSources ??= new Map<string, Held>())

function state(orgId: string, name: string): Held {
  const at = `${orgId}:${name}`
  let found = held.get(at)
  if (!found) {
    found = { enabled: false, settings: {}, acceptedBy: null, acceptedAt: null, key: null, tagged: name === 'apollo' ? { values: 0, leads: 0 } : { values: 214, leads: 61 }, purge: null }
    held.set(at, found)
  }
  return found
}

const open = (name: string, label: string, description: string, licence: string, url: string): Source => ({
  name, label, description, kind: 'bulk', capabilities: ['discover'], countries: null, credential_scope: 'none', credential_fields: [],
  available: true, unavailable_reason: null, default_enabled: true, enabled: true, settings: {}, connection: null,
  acknowledgement: { required: false, version: null, text: null, current: false }, status: 'ok', last_error: null,
  licence: { name: licence, url, attribution: null, resale: 'allowed' }, release: null, last_refreshed_at: null,
})

function google(found: Held): Source {
  const accepted = found.acceptedAt !== null
  return {
    name: 'google_places', label: 'Google Places',
    description: "Google's business listings, fetched with your own Google Maps Platform key and billed to you by Google. Storing and exporting this data is not permitted by Google's terms.",
    kind: 'live', capabilities: ['discover'], countries: null, credential_scope: 'org',
    credential_fields: [{ name: 'api_key', label: 'API key', secret: true }], available: true, unavailable_reason: null,
    default_enabled: false, enabled: found.enabled, settings: found.settings,
    connection: found.key ? { id: found.key.id, configured: true, status: found.key.status, hint: found.key.hint } : null,
    acknowledgement: { required: true, version: VERSION, text: STATEMENT, current: accepted, acknowledged_at: found.acceptedAt, acknowledged_by: found.acceptedBy },
    status: found.key?.status === 'needs_reauth' ? 'error' : found.key && accepted ? 'ok' : 'unconfigured',
    last_error: found.key?.status === 'needs_reauth' ? 'The provider refused the key. Replace it, or test it again.' : null,
    licence: { name: 'Google Maps Platform Terms', url: 'https://cloud.google.com/maps-platform/terms', attribution: 'Source: Google', resale: 'customer_risk' },
    release: null, last_refreshed_at: null,
  }
}

/** Apollo as the API shows it: no key field, and the linked connection with its status now. */
function apollo(found: Held, token: string | undefined): Source {
  const linked = found.key ? connectionOf(token, found.key.id) : undefined
  const status = linked?.status ?? 'disconnected'
  return {
    name: 'apollo', label: 'Apollo',
    description: "Company details for a lead's domain and, for a search that keeps personal addresses, one named person there, from your own Apollo account and paid in your Apollo credits.",
    kind: 'live', capabilities: ['enrich_place'], countries: null, credential_scope: 'org', credential_fields: [], available: true, unavailable_reason: null,
    default_enabled: false, enabled: found.enabled, settings: found.settings,
    connection: found.key ? { id: found.key.id, configured: status !== 'disconnected', status, hint: linked?.credentials_hint ?? null } : null,
    acknowledgement: { required: false, version: null, text: null, current: false, acknowledged_at: null, acknowledged_by: null },
    status: status === 'needs_reauth' ? 'error' : status === 'active' ? 'ok' : 'unconfigured',
    last_error: status === 'needs_reauth' ? 'The provider refused the key. Replace it, or test it again.' : null,
    licence: { name: "Apollo Terms of Service (results are for the connecting organisation's own use)", url: 'https://www.apollo.io/terms', attribution: null, resale: 'org_only' },
    release: null, last_refreshed_at: null,
  }
}

const listed = (orgId: string, token: string | undefined): Source[] => [
  open('overture', 'Overture Maps', 'Open places data from the Overture Maps Foundation, refreshed about monthly.', 'CDLA Permissive 2.0', 'https://docs.overturemaps.org/attribution/'),
  google(state(orgId, 'google_places')),
  apollo(state(orgId, 'apollo'), token),
  { ...open('foursquare_api', 'Foursquare Places API', '', 'Foursquare', 'https://foursquare.com'), credential_scope: 'org', available: false, enabled: false, unavailable_reason: "Not available yet. We are confirming this provider's terms." },
]

function purgeState(found: Held): SourcePurgeState {
  const purge = found.purge
  if (purge && Date.now() - purge.startedAt >= PURGE_MS) found.tagged = { values: 0, leads: 0 }
  const done = purge !== null && Date.now() - purge.startedAt >= PURGE_MS
  return {
    tagged_values: found.tagged.values,
    tagged_leads: found.tagged.leads,
    last_purge: purge
      ? { id: purge.id, status: done ? 'done' : 'running', started_at: new Date(purge.startedAt).toISOString(), finished_at: done ? new Date(purge.startedAt + PURGE_MS).toISOString() : null, deleted_values: done ? purge.values : null }
      : null,
  }
}

const ok = (body: unknown, status = 200): Answer => ({ status, body })
const refuse = (status: number, code: string, message: string, fields?: Record<string, string>) => new MockError(status, code, message, fields)

export function handle(method: string, path: string, body: Record<string, unknown>, token: string | undefined): Answer | null {
  const [group, name, action] = path.split('/')
  if (group !== 'sources') return null
  const info = store.sessionInfo(token)
  if (!info.org || !info.role) throw refuse(403, 'no_active_org', 'Choose an organisation first.')
  const orgId = info.org.id
  const need = (role: Role) => {
    if (RANK[info.role as Role] < RANK[role]) throw role === 'owner' ? refuse(403, 'owner_required', 'Only an organisation owner can do this.') : refuse(403, 'forbidden', 'Your role cannot do this.')
  }
  if (!name) return method === 'GET' ? ok({ data: listed(orgId, token) }) : null
  if (!OWN.includes(name)) {
    const all = listed(orgId, token)
    if (!all.some((source) => source.name === name)) throw refuse(404, 'not_found', 'Not found.')
    if (method === 'GET' && !action) return ok(all.find((source) => source.name === name))
    throw refuse(409, 'conflict', 'Open sources cannot be turned on or off for one organisation yet.')
  }
  const found = state(orgId, name)
  return name === 'apollo' ? apolloRoute(method, action, body, found, token, need) : googleRoute(method, action, body, found, info.user.id, need)
}

type Need = (role: Role) => void

function purgeRoute(method: string, found: Held, need: Need): Answer | null {
  if (method === 'GET') return ok(purgeState(found))
  if (method !== 'POST') return null
  need('admin')
  if (purgeState(found).last_purge?.status === 'running') throw refuse(409, 'conflict', 'A purge of this source is already running.')
  found.purge = { id: nextId('purge'), startedAt: Date.now(), values: found.tagged.values }
  return ok({ purge_id: found.purge.id }, 202)
}

function setCaps(found: Held, sent: Record<string, unknown>) {
  for (const [key, value] of Object.entries(sent)) {
    if (!CAPS.includes(key)) throw refuse(422, 'validation_failed', 'The request is not valid.', { [`settings.${key}`]: 'is not a setting of this source' })
    if (value === null) delete found.settings[key]
    else found.settings[key] = Number(value)
  }
}

/** Apollo: linked with PATCH `connection_id`, unlinked with DELETE credentials; it has no key or statement. */
function apolloRoute(method: string, action: string | undefined, body: Record<string, unknown>, found: Held, token: string | undefined, need: Need): Answer | null {
  if (action === 'purge') return purgeRoute(method, found, need)
  switch (`${method} ${action ?? ''}`.trim()) {
    case 'GET':
      return ok(apollo(found, token))
    case 'PATCH': {
      need('admin')
      if (typeof body.connection_id === 'string') {
        const linked = connectionOf(token, body.connection_id)
        if (linked?.provider !== 'apollo' || linked.status !== 'active') throw refuse(422, 'validation_failed', 'The request is not valid.', { connection_id: 'is not an active apollo connection of this organisation' })
        found.key = { id: linked.id, hint: linked.credentials_hint, status: 'active' }
      }
      setCaps(found, (body.settings ?? {}) as Record<string, unknown>)
      if (body.enabled === true && apollo(found, token).connection?.configured !== true) throw refuse(409, 'conflict', 'Connect the provider under Integrations and send its `connection_id` first.')
      if (typeof body.enabled === 'boolean') found.enabled = body.enabled
      return ok(apollo(found, token))
    }
    case 'POST acknowledge':
      throw refuse(422, 'validation_failed', 'The request is not valid.', { acknowledgement_version: 'this source has no statement to accept' })
    case 'PUT credentials':
      throw refuse(409, 'conflict', "This source uses the organisation's connection under Integrations: send its `connection_id` to PATCH /sources/{name}.")
    case 'DELETE credentials':
      need('admin')
      found.key = null
      found.enabled = false
      return { status: 204 }
    case 'POST test':
      throw refuse(409, 'conflict', 'This source has no key of its own: test its connection under Integrations.')
    default:
      return null
  }
}

function googleRoute(method: string, action: string | undefined, body: Record<string, unknown>, found: Held, userId: string, need: Need): Answer | null {
  if (action === 'purge') return purgeRoute(method, found, need)
  switch (`${method} ${action ?? ''}`.trim()) {
    case 'GET':
      return ok(google(found))
    case 'PATCH': {
      need('admin')
      if (body.connection_id !== undefined) throw refuse(422, 'validation_failed', 'The request is not valid.', { connection_id: 'this source takes its key through PUT /sources/{name}/credentials' })
      setCaps(found, (body.settings ?? {}) as Record<string, unknown>)
      if (body.enabled === true) {
        if (!found.acceptedAt) throw refuse(403, 'source_not_acknowledged', "An organisation owner must accept this source's statement first.")
        if (!found.key) throw refuse(409, 'conflict', 'Add a working key for this source first.')
      }
      if (typeof body.enabled === 'boolean') found.enabled = body.enabled
      return ok(google(found))
    }
    case 'POST acknowledge':
      need('owner')
      if (body.accepted !== true || body.acknowledgement_version !== VERSION) throw refuse(422, 'validation_failed', 'The request is not valid.', { accepted: 'must be true' })
      found.acceptedBy = userId
      found.acceptedAt = new Date().toISOString()
      return ok(google(found))
    case 'PUT credentials': {
      need('admin')
      if (!found.acceptedAt) throw refuse(409, 'conflict', "An organisation owner must accept this source's statement before a key is added.")
      const key = String((body.credentials as Record<string, unknown> | undefined)?.api_key ?? '').trim()
      if (!key || key.startsWith('bad')) throw refuse(422, 'validation_failed', 'The request is not valid.', { 'credentials.api_key': 'Google refused the key (API key not valid).' })
      found.key = { id: found.key?.id ?? nextId('conn'), hint: key.slice(-4), status: 'active' }
      found.enabled = true
      return ok(google(found))
    }
    case 'DELETE credentials':
      need('admin')
      found.key = null
      found.enabled = false
      return { status: 204 }
    case 'POST test':
      need('admin')
      if (!found.key) throw refuse(409, 'conflict', 'This source has no key to test.')
      return ok({ ok: true, message: 'The provider accepted the key.', checked_at: new Date().toISOString() })
    default:
      return null
  }
}
