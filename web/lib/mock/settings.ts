/* The mock backend's settings and usage endpoints (PROSPEKTOR_API_MOCK=1): members, invitations,
   API keys, sessions, the ledger, the usage counters and the suppression list. Not the API; close
   enough to docs/07-api/api-v2.md §4 to §6, §14 and §16 to walk the screens. Invented data only. */

import type { Role } from '@/lib/types/api'
import type { ApiKey, Invitation, LedgerEntry, Member, SessionEntry, SuppressionEntry, UsageRow } from '@/lib/types/settings'
import * as store from './store'
import { COSTS, MockError, nextId, SIGNUP_CREDITS } from './store'

interface OrgState {
  members: Member[]
  invitations: Invitation[]
  keys: ApiKey[]
  ledger: LedgerEntry[]
  usage: UsageRow[]
  suppression: (SuppressionEntry & { hidden: string })[]
  counter: number
}

interface State {
  orgs: Map<string, OrgState>
  /** Other devices of each user, by user id; the current session is added on read. */
  devices: Map<string, SessionEntry[]>
}

const holder = globalThis as typeof globalThis & { __pkMockSettings?: State }
const state = (holder.__pkMockSettings ??= { orgs: new Map(), devices: new Map() })

const DAY = 864e5
const iso = (at: number) => new Date(at).toISOString()
const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 }

interface Who {
  orgId: string
  userId: string
  role: Role
  token: string | undefined
}

function who(token: string | undefined): Who {
  const info = store.sessionInfo(token)
  if (!info.org || !info.role) throw new MockError(403, 'no_active_org', 'Choose an organisation first.')
  return { orgId: info.org.id, userId: info.user.id, role: info.role, token }
}

function need(caller: Who, role: Role) {
  if (RANK[caller.role] < RANK[role]) throw new MockError(403, 'forbidden', 'Your role cannot do this.')
}

const notFound = () => new MockError(404, 'not_found', 'Not found.')

/* A month of invented activity for the demo organisation; a new one has only its starting grant. */
function seedActivity(org: OrgState, userId: string, now: number) {
  const today = Date.UTC(new Date(now).getUTCFullYear(), new Date(now).getUTCMonth(), new Date(now).getUTCDate())
  const entries: Omit<LedgerEntry, 'id'>[] = [
    { delta: SIGNUP_CREDITS, kind: 'grant', reason: 'signup', actor: { type: 'system', id: null }, created_at: iso(today - 34 * DAY) },
    { delta: 6000, kind: 'grant', reason: 'Pilot top-up', actor: { type: 'operator', id: null }, created_at: iso(today - 31 * DAY) },
  ]
  for (let back = 29; back >= 0; back -= 1) {
    const at = today - back * DAY
    const weekday = new Date(at).getUTCDay()
    const wave = (back * 37 + 11) % 9
    const leads = weekday === 0 || weekday === 6 || wave < 3 ? 0 : 40 + wave * 22
    if (leads === 0) continue
    const verified = wave % 2 === 0 ? Math.round(leads * 0.6) : 0
    const day = iso(at).slice(0, 10)
    const searchId = `srch_01JMOCKLEDGER${String(back).padStart(4, '0')}`
    org.usage.push({ day, metric: 'leads', value: leads, est_cost_usd: 0 })
    entries.push({ delta: -leads * COSTS.per_lead, kind: 'settle', metric: 'lead', units: leads, unit_cost: COSTS.per_lead, search_id: searchId, reason: '', actor: { type: 'user', id: userId }, created_at: iso(at + 10 * 36e5) })
    if (verified > 0) {
      org.usage.push({ day, metric: 'verified_emails', value: verified, est_cost_usd: 0 })
      entries.push({ delta: -verified * COSTS.per_verified_email, kind: 'settle', metric: 'verified_email', units: verified, unit_cost: COSTS.per_verified_email, search_id: searchId, reason: '', actor: { type: 'user', id: userId }, created_at: iso(at + 10 * 36e5 + 1000) })
    }
    org.usage.push({ day, metric: 'credits_spent', value: leads * COSTS.per_lead + verified * COSTS.per_verified_email, est_cost_usd: 0 })
  }
  org.ledger = entries.map((entry, index) => ({ ...entry, id: index + 1 })).reverse()
}

function orgState(caller: Who): OrgState {
  const held = state.orgs.get(caller.orgId)
  if (held) return held
  const info = store.sessionInfo(caller.token)
  const now = Date.now()
  const org: OrgState = {
    members: [{ user_id: info.user.id, email: info.user.email, name: info.user.name, role: caller.role, joined_at: iso(now - 40 * DAY), last_login_at: iso(now) }],
    invitations: [],
    keys: [],
    ledger: [],
    usage: [],
    suppression: [],
    counter: 0,
  }
  if (store.caller(caller.token).demo) {
    org.members.push(
      { user_id: nextId('usr'), email: 'sam@harbourline.example', name: 'Sam Okafor', role: 'admin', joined_at: iso(now - 30 * DAY), last_login_at: iso(now - 2 * DAY) },
      { user_id: nextId('usr'), email: 'alex@harbourline.example', name: 'Alex Chen', role: 'member', joined_at: iso(now - 12 * DAY), last_login_at: null },
    )
    org.invitations.push({ id: nextId('inv'), email: 'maria@harbourline.example', role: 'member', invited_by: info.user.id, created_at: iso(now - DAY), expires_at: iso(now + 6 * DAY) })
    org.keys.push({ id: nextId('key'), hint: 'pk_live_…a1b2', label: 'Nightly sync', scopes: ['read', 'write'], created_by: info.user.id, created_at: iso(now - 20 * DAY), last_used_at: iso(now - 36e5), expires_at: null, revoked_at: null })
    seedActivity(org, info.user.id, now)
    for (const [index, hidden] of ['optout@northside.example', 'kingsway.example'].entries()) {
      org.suppression.push({ id: index + 1, kind: hidden.includes('@') ? 'email' : 'domain', value_hash: `mock${index}`, reason: index === 0 ? 'Asked by phone' : null, origin: index === 0 ? 'manual' : 'lead_action', provider: null, source_ref: null, created_by: info.user.id, created_at: iso(now - (index + 2) * DAY), hidden })
    }
    org.counter = org.suppression.length
  } else {
    org.ledger = [{ id: 1, delta: SIGNUP_CREDITS, kind: 'grant', reason: 'signup', actor: { type: 'system', id: null }, created_at: iso(now) }]
  }
  state.orgs.set(caller.orgId, org)
  return org
}

/** Offset paging behind an opaque-looking cursor, as the screens only ever pass it back. */
function page<T>(rows: T[], query: URLSearchParams, fallback: number) {
  const limit = Math.min(500, Math.max(1, Number(query.get('limit')) || fallback))
  const from = Number(query.get('cursor')?.replace('mock-', '')) || 0
  const next = from + limit < rows.length ? `mock-${from + limit}` : null
  return { data: rows.slice(from, from + limit), next_cursor: next }
}

function sessions(token: string | undefined): SessionEntry[] {
  const info = store.sessionInfo(token)
  const now = Date.now()
  if (!state.devices.has(info.user.id)) {
    state.devices.set(info.user.id, [
      { id: nextId('sess'), created_at: iso(now - 9 * DAY), last_seen_at: iso(now - 3 * DAY), expires_at: iso(now + 21 * DAY), ip: '203.0.113.24', user_agent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1', current: false },
    ])
  }
  const current: SessionEntry = { id: info.session.id, created_at: info.session.created_at, last_seen_at: iso(now), expires_at: info.session.expires_at, ip: '127.0.0.1', user_agent: null, current: true }
  return [current, ...state.devices.get(info.user.id)!]
}

/** An email, a registrable-looking domain, or neither. Shared domains cannot be suppressed whole. */
function parse(value: string): { kind: 'email' | 'domain'; normal: string } | { error: string } {
  const text = value.trim().toLowerCase()
  if (/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(text)) return { kind: 'email', normal: text }
  if (/^([a-z0-9-]+\.)+[a-z]{2,}$/.test(text)) {
    if (['gmail.com', 'outlook.com', 'facebook.com', 'yahoo.com'].includes(text)) return { error: 'is a shared domain and cannot be suppressed as a whole' }
    return { kind: 'domain', normal: text }
  }
  return { error: 'is not an email address or a domain' }
}

function addValues(org: OrgState, userId: string, values: { value: string; reason?: string | null }[], origin: 'manual' | 'import') {
  let added = 0
  let already = 0
  const invalid: { value: string; error: string }[] = []
  for (const sent of values) {
    const parsed = parse(sent.value)
    if ('error' in parsed) {
      invalid.push({ value: sent.value, error: parsed.error })
    } else if (org.suppression.some((entry) => entry.hidden === parsed.normal)) {
      already += 1
    } else {
      org.counter += 1
      org.suppression.unshift({ id: org.counter, kind: parsed.kind, value_hash: `mock${org.counter}`, reason: sent.reason ?? null, origin, provider: null, source_ref: null, created_by: userId, created_at: iso(Date.now()), hidden: parsed.normal })
      added += 1
    }
  }
  return { added, already, invalid }
}

/** The entry as the API returns it: the value itself never leaves. */
function shown(entry: OrgState['suppression'][number]): SuppressionEntry {
  const copy: SuppressionEntry & { hidden?: string } = { ...entry }
  delete copy.hidden
  return copy
}

export interface Answer {
  status: number
  body?: unknown
  /** The session ended with this call: the route clears its cookies. */
  signedOut?: boolean
}

const ok = (body: unknown, status = 200): Answer => ({ status, body })
const done: Answer = { status: 204 }

/** A multipart upload: the one body that is not JSON (api-v2.md §14). */
export async function importFile(token: string | undefined, form: FormData): Promise<Answer> {
  const caller = who(token)
  need(caller, 'admin')
  const file = form.get('file')
  if (!(file instanceof Blob)) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { file: 'is required' })
  const lines = (await file.text()).split(/\r?\n/).map((line) => line.split(',')[0].trim()).filter((line) => line && !['email', 'domain'].includes(line.toLowerCase()))
  const result = addValues(orgState(caller), caller.userId, lines.map((value) => ({ value })), 'import')
  return ok({
    added: result.added,
    already_present: result.already,
    invalid_count: result.invalid.length,
    invalid_sample: result.invalid.slice(0, 20).map((bad) => ({ line: lines.indexOf(bad.value) + 1, value: bad.value, error: bad.error })),
  })
}

/** Answers a settings or usage route, or returns null for the route to try elsewhere. */
export function handle(method: string, path: string, body: Record<string, unknown>, query: URLSearchParams, token: string | undefined): Answer | null {
  const [first, second, third] = path.split('/')
  const route = `${method} ${path}`

  switch (route) {
    case 'GET auth/sessions':
      return ok({ data: sessions(token) })
    case 'POST auth/logout-all':
      store.logoutAll(token)
      return { status: 204, signedOut: true }
    case 'POST auth/password/change':
      store.changePassword(token, body)
      return done
    case 'PATCH account':
      return ok(store.renameUser(token, body.name))
    case 'DELETE account':
      store.confirmPassword(token, body.current_password)
      store.deleteAccount(token)
      return { status: 204, signedOut: true }
    case 'GET org':
      return ok(store.sessionInfo(token).org)
    case 'PATCH org':
      need(who(token), 'admin')
      return ok(store.patchOrg(token, body))
    case 'DELETE org': {
      const caller = who(token)
      need(caller, 'owner')
      store.confirmPassword(token, body.current_password)
      if (body.confirm_name !== store.sessionInfo(token).org?.name) {
        throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { confirm_name: "does not match the organisation's name" })
      }
      store.dropActiveOrg(token)
      return ok({ purge_after: iso(Date.now() + 30 * DAY) }, 202)
    }
    case 'GET org/members':
      return ok(page(orgState(who(token)).members, query, 50))
    case 'GET org/invitations': {
      const caller = who(token)
      need(caller, 'admin')
      return ok({ data: orgState(caller).invitations })
    }
    case 'POST org/invitations': {
      const caller = who(token)
      need(caller, body.role === 'owner' ? 'owner' : 'admin')
      const org = orgState(caller)
      const email = String(body.email ?? '').trim().toLowerCase()
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { email: 'Enter a valid email address.' })
      if (org.members.some((member) => member.email === email)) throw new MockError(409, 'conflict', 'That person is already a member.')
      org.invitations = org.invitations.filter((invitation) => invitation.email !== email)
      const invitation: Invitation = { id: nextId('inv'), email, role: body.role as Role, invited_by: caller.userId, created_at: iso(Date.now()), expires_at: iso(Date.now() + 7 * DAY) }
      org.invitations.unshift(invitation)
      return ok({ ...invitation, accept_url: `http://localhost:3220/signup?invitation=mock-${invitation.id}` }, 201)
    }
    case 'GET api-keys': {
      const caller = who(token)
      need(caller, 'admin')
      return ok({ data: orgState(caller).keys.filter((key) => key.revoked_at === null) })
    }
    case 'POST api-keys': {
      const caller = who(token)
      need(caller, 'admin')
      const label = String(body.label ?? '').trim()
      // The fixture label "old session" plays a session older than 15 minutes.
      if (label.toLowerCase() === 'old session' && !body.current_password) {
        throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { current_password: 'is required' })
      }
      if (body.current_password) store.confirmPassword(token, body.current_password)
      const tail = crypto.randomUUID().replace(/-/g, '')
      const key: ApiKey = { id: nextId('key'), hint: `pk_live_…${tail.slice(-4)}`, label, scopes: (body.scopes as string[] | undefined) ?? ['read', 'write'], created_by: caller.userId, created_at: iso(Date.now()), last_used_at: null, expires_at: null, revoked_at: null }
      orgState(caller).keys.unshift(key)
      return ok({ ...key, secret: `pk_live_mock_${tail}` }, 201)
    }
    case 'GET credits/ledger': {
      const org = orgState(who(token))
      const [kind, actor] = [query.get('kind'), query.get('actor_id')]
      return ok(page(org.ledger.filter((entry) => (!kind || entry.kind === kind) && (!actor || entry.actor.id === actor)), query, 50))
    }
    case 'GET usage': {
      const org = orgState(who(token))
      const [from, to] = [query.get('from') ?? '', query.get('to') ?? '']
      const metrics = (query.get('metric') ?? '').split(',').filter(Boolean)
      const data = org.usage.filter((row) => row.day! >= from && row.day! <= to && (metrics.length === 0 || metrics.includes(row.metric)))
      return ok({ from, to, data })
    }
    case 'GET suppression': {
      const org = orgState(who(token))
      const [kind, origin, value] = [query.get('kind'), query.get('origin'), query.get('value')]
      const wanted = value ? parse(value) : null
      if (wanted && 'error' in wanted) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { value: wanted.error })
      const rows = org.suppression.filter((entry) => (!kind || entry.kind === kind) && (!origin || entry.origin === origin) && (!wanted || entry.hidden === wanted.normal))
      return ok(page(rows.map(shown), query, 50))
    }
    case 'POST suppression': {
      const caller = who(token)
      const result = addValues(orgState(caller), caller.userId, (body.entries as { value: string; reason?: string }[] | undefined) ?? [], 'manual')
      return ok({ added: result.added, already_present: result.already, invalid: result.invalid })
    }
    case 'POST suppression/check': {
      const org = orgState(who(token))
      const results = ((body.values as string[] | undefined) ?? []).map((value) => {
        const parsed = parse(value)
        if ('error' in parsed) return { value, kind: null, blocked: false, by: null }
        const domain = parsed.kind === 'email' ? parsed.normal.split('@')[1] : parsed.normal
        const listed = org.suppression.some((entry) => entry.hidden === parsed.normal || entry.hidden === domain)
        // The fixture domain "globalopt.example" plays the global list.
        const global = domain === 'globalopt.example'
        return { value, kind: parsed.kind, blocked: listed || global, by: listed ? 'org' : global ? 'global' : null }
      })
      return ok({ results })
    }
  }

  if (first === 'auth' && second === 'sessions' && third && method === 'DELETE') {
    const info = store.sessionInfo(token)
    const devices: SessionEntry[] = state.devices.get(info.user.id) ?? []
    if (!devices.some((device) => device.id === third)) throw notFound()
    state.devices.set(info.user.id, devices.filter((device) => device.id !== third))
    return done
  }

  if (first === 'org' && second === 'members' && third) {
    const caller = who(token)
    const org = orgState(caller)
    const id = third === 'me' ? caller.userId : third
    const member = org.members.find((entry) => entry.user_id === id)
    if (!member) throw notFound()
    const owners = org.members.filter((entry) => entry.role === 'owner').length
    if (method === 'PATCH') {
      const role = body.role as Role
      need(caller, role === 'owner' || member.role === 'owner' ? 'owner' : 'admin')
      if (member.role === 'owner' && role !== 'owner' && owners === 1) throw new MockError(409, 'last_owner', 'An organisation always has an owner.')
      member.role = role
      if (id === caller.userId) store.setOwnRole(token, role)
      return ok(member)
    }
    if (method === 'DELETE') {
      if (id !== caller.userId) need(caller, member.role === 'owner' ? 'owner' : 'admin')
      if (member.role === 'owner' && owners === 1) throw new MockError(409, 'last_owner', 'An organisation always has an owner.')
      org.members = org.members.filter((entry) => entry.user_id !== id)
      if (id === caller.userId) store.dropActiveOrg(token)
      return done
    }
  }

  if (first === 'org' && second === 'invitations' && third && method === 'DELETE') {
    const caller = who(token)
    need(caller, 'admin')
    const org = orgState(caller)
    if (!org.invitations.some((invitation) => invitation.id === third)) throw notFound()
    org.invitations = org.invitations.filter((invitation) => invitation.id !== third)
    return done
  }

  if (first === 'api-keys' && second && method === 'DELETE') {
    const caller = who(token)
    need(caller, 'admin')
    const key = orgState(caller).keys.find((entry) => entry.id === second)
    if (!key) throw notFound()
    key.revoked_at = iso(Date.now())
    return done
  }

  if (first === 'suppression' && second && method === 'DELETE') {
    const caller = who(token)
    need(caller, 'admin')
    const org = orgState(caller)
    if (!org.suppression.some((entry) => String(entry.id) === second)) throw notFound()
    org.suppression = org.suppression.filter((entry) => String(entry.id) !== second)
    return done
  }

  return null
}
