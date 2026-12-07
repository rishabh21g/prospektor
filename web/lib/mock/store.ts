/* In-memory fixtures behind PROSPEKTOR_API_MOCK=1, so the v2 screens can be walked with no
   backend. It mimics docs/07-api/api-v2.md §4 closely enough for the UI; it is not the API.
   State lives in this process and is lost on restart. Sample data is invented (.example). */

import type { Costs, Meta, Org, Role, SessionInfo, User } from '@/lib/types/api'

interface Account {
  user: User
  password: string
  orgs: { org: Org; role: Role }[]
  activeOrgId: string
}

interface Store {
  accounts: Map<string, Account>
  sessions: Map<string, { email: string; id: string; createdAt: string }>
  balances: Map<string, number>
  counter: number
}

export const DEMO_EMAIL = 'demo@harbourline.example'
export const DEMO_PASSWORD = 'correct-horse-battery'
export const SIGNUP_CREDITS = 500

const COMMON_PASSWORDS = new Set(['password123', 'passwordpassword', '1234567890', 'qwertyuiop'])

const now = () => new Date().toISOString()

function newId(store: Store, prefix: string) {
  store.counter += 1
  return `${prefix}_01JMOCK${String(store.counter).padStart(8, '0')}`
}

function newOrg(store: Store, name: string): Org {
  return {
    id: newId(store, 'org'),
    name,
    country: null,
    settings: { include_personal_default: false, lead_retention_days: 365, max_running_searches: 3, distance_unit: 'km' },
    created_at: now(),
  }
}

function seed(): Store {
  const store: Store = { accounts: new Map(), sessions: new Map(), balances: new Map(), counter: 0 }
  const harbourline = newOrg(store, 'Harbourline Sales')
  const second = newOrg(store, 'Northside Dental Supply')
  const third = newOrg(store, 'Kingsway Lettings')
  store.balances.set(harbourline.id, 4120)
  store.balances.set(second.id, 38)
  store.balances.set(third.id, 0)
  store.accounts.set(DEMO_EMAIL, {
    user: { id: newId(store, 'usr'), email: DEMO_EMAIL, name: 'Priya Shah', email_verified: true, created_at: now() },
    password: DEMO_PASSWORD,
    orgs: [{ org: harbourline, role: 'owner' }, { org: second, role: 'member' }, { org: third, role: 'admin' }],
    activeOrgId: harbourline.id,
  })
  return store
}

// Route handlers can be re-evaluated in development; the store must outlive that.
const holder = globalThis as typeof globalThis & { __pkMockStore?: Store }
const store = (holder.__pkMockStore ??= seed())

export function emailMode(): Meta['email_mode'] {
  const mode = (process.env.PROSPEKTOR_MOCK_EMAIL_MODE ?? 'off').trim()
  return mode === 'smtp' || mode === 'log' ? mode : 'off'
}

export function meta(): Meta {
  return {
    version: 'mock',
    env: 'dev',
    signup_mode: 'open',
    signup_credits: SIGNUP_CREDITS,
    email_mode: emailMode(),
    email_verification_required: emailMode() === 'smtp',
    features: { scoring: false, verification: false, email_finding: false, browser_crawl: false },
    limits: { export_sync_rows: 1000, bulk_selection: 5000 },
  }
}

export const COSTS: Costs = {
  per_lead: 1,
  per_scored_lead: 2,
  per_verified_email: 1,
  per_found_email: 3,
  per_enrich: 1,
  per_draft: 1,
  paid_calls: {},
  placeholder: true,
}

export class MockError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly fields?: Record<string, string>,
    readonly retryAfter?: number,
    readonly details?: Record<string, unknown>,
  ) {
    super(message)
  }
}

function checkPassword(password: string, email: string) {
  const local = email.split('@')[0].toLowerCase()
  let reason: string | null = null
  if (password.length < 10) reason = 'Use at least 10 characters.'
  else if (password.length > 128) reason = 'Use at most 128 characters.'
  else if (COMMON_PASSWORDS.has(password.toLowerCase())) reason = 'That password is too common. Choose another.'
  else if (local.length >= 4 && password.toLowerCase().includes(local)) reason = 'A password cannot contain your email address.'
  if (reason) throw new MockError(422, 'weak_password', reason, { password: reason })
}

function orgNameFor(email: string) {
  const domain = email.split('@')[1] ?? ''
  if (!domain || ['gmail.com', 'outlook.com', 'yahoo.com', 'icloud.com'].includes(domain)) return 'My workspace'
  const label = domain.split('.')[0]
  return label.charAt(0).toUpperCase() + label.slice(1)
}

function startSession(email: string) {
  const token = `mock-${crypto.randomUUID()}`
  store.sessions.set(token, { email, id: newId(store, 'sess'), createdAt: now() })
  return token
}

export function sessionInfo(token: string | undefined): SessionInfo {
  const session = token ? store.sessions.get(token) : undefined
  const account = session ? store.accounts.get(session.email) : undefined
  if (!session || !account) throw new MockError(401, 'unauthenticated', 'Sign in to continue.')
  const active = account.orgs.find((entry) => entry.org.id === account.activeOrgId) ?? account.orgs[0]
  return {
    user: account.user,
    org: active?.org ?? null,
    role: active?.role ?? null,
    memberships: account.orgs.map(({ org, role }) => ({ org_id: org.id, org_name: org.name, role })),
    session: { id: session.id, created_at: session.createdAt, expires_at: new Date(Date.now() + 30 * 864e5).toISOString() },
    csrf_token: `csrf-${session.id}`,
    is_platform_admin: false,
  }
}

export function signup(body: { email?: unknown; password?: unknown; accept_terms?: unknown }) {
  const email = String(body.email ?? '').trim().toLowerCase()
  const password = String(body.password ?? '')
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
    throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { email: 'Enter a valid email address.' })
  }
  if (body.accept_terms !== true) {
    throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { accept_terms: 'must be true' })
  }
  // Fixture triggers for states that need a real backend to reach.
  if (email.startsWith('ratelimit@')) throw new MockError(429, 'rate_limited', 'Too many sign-ups from this address.', undefined, 180)
  if (store.accounts.has(email)) throw new MockError(409, 'email_taken', 'That email already has an account.')
  checkPassword(password, email)

  const org = newOrg(store, orgNameFor(email))
  // In first-build mode the starting credits are there at once; otherwise they wait for verification.
  store.balances.set(org.id, emailMode() === 'smtp' ? 0 : SIGNUP_CREDITS)
  store.accounts.set(email, {
    user: { id: newId(store, 'usr'), email, name: '', email_verified: false, created_at: now() },
    password,
    orgs: [{ org, role: 'owner' }],
    activeOrgId: org.id,
  })
  return startSession(email)
}

export function login(body: { email?: unknown; password?: unknown }) {
  const email = String(body.email ?? '').trim().toLowerCase()
  if (email.startsWith('locked@')) {
    throw new MockError(429, 'account_locked', 'Too many failed attempts. Try again shortly.', undefined, 60)
  }
  const account = store.accounts.get(email)
  if (!account || account.password !== String(body.password ?? '')) {
    throw new MockError(401, 'invalid_credentials', 'That email and password do not match.')
  }
  return startSession(email)
}

export function logout(token: string | undefined) {
  if (token) store.sessions.delete(token)
}

export function switchOrg(token: string | undefined, orgId: unknown) {
  const info = sessionInfo(token)
  const account = store.accounts.get(info.user.email)!
  if (!account.orgs.some((entry) => entry.org.id === orgId)) throw new MockError(404, 'not_found', 'Not found.')
  account.activeOrgId = String(orgId)
  return sessionInfo(token)
}

/** Any token works except the fixture word "expired". */
function checkToken(token: unknown) {
  if (typeof token !== 'string' || !token || token === 'expired') {
    throw new MockError(422, 'invalid_token', 'This link has expired.')
  }
}

export function resetPassword(body: { token?: unknown; password?: unknown }) {
  checkToken(body.token)
  const account = store.accounts.get(DEMO_EMAIL)!
  checkPassword(String(body.password ?? ''), DEMO_EMAIL)
  account.password = String(body.password)
  return startSession(DEMO_EMAIL)
}

export function verifyEmail(sessionToken: string | undefined, body: { token?: unknown }) {
  checkToken(body.token)
  const session = sessionToken ? store.sessions.get(sessionToken) : undefined
  const account = session ? store.accounts.get(session.email) : undefined
  if (!account || account.user.email_verified) return
  account.user.email_verified = true
  const org = account.orgs[0]?.org
  if (org && emailMode() === 'smtp') store.balances.set(org.id, (store.balances.get(org.id) ?? 0) + SIGNUP_CREDITS)
}

/** The caller's organisation and user, for the handlers in world.ts. */
export function caller(token: string | undefined) {
  const info = sessionInfo(token)
  if (!info.org) throw new MockError(403, 'no_active_org', 'Choose an organisation first.')
  return { orgId: info.org.id, userId: info.user.id, demo: info.user.email === DEMO_EMAIL && info.org.name === 'Harbourline Sales' }
}

export const balanceOf = (orgId: string) => store.balances.get(orgId) ?? 0

export function adjustBalance(orgId: string, delta: number) {
  store.balances.set(orgId, balanceOf(orgId) + delta)
}

export const nextId = (prefix: string) => newId(store, prefix)

export function credits(token: string | undefined, reserved = 0) {
  const info = sessionInfo(token)
  return { balance: info.org ? balanceOf(info.org.id) : 0, reserved, costs: COSTS }
}

/* Account and organisation changes for the settings screens (lib/mock/settings.ts). */

function accountOf(token: string | undefined): Account {
  const info = sessionInfo(token)
  return store.accounts.get(info.user.email)!
}

export function confirmPassword(token: string | undefined, password: unknown) {
  if (accountOf(token).password !== String(password ?? '')) throw new MockError(401, 'invalid_credentials', 'That password is not right.')
}

export function renameUser(token: string | undefined, name: unknown): User {
  const account = accountOf(token)
  if (typeof name === 'string') account.user = { ...account.user, name: name.trim() }
  return account.user
}

export function changePassword(token: string | undefined, body: { current_password?: unknown; new_password?: unknown }) {
  const account = accountOf(token)
  confirmPassword(token, body.current_password)
  checkPassword(String(body.new_password ?? ''), account.user.email)
  account.password = String(body.new_password)
}

export function patchOrg(token: string | undefined, patch: { name?: unknown; country?: unknown; settings?: Partial<Org['settings']> }): Org {
  const account = accountOf(token)
  const entry = account.orgs.find((held) => held.org.id === account.activeOrgId)
  if (!entry) throw new MockError(403, 'no_active_org', 'Choose an organisation first.')
  if (typeof patch.name === 'string' && patch.name.trim()) entry.org.name = patch.name.trim()
  if (typeof patch.country === 'string') entry.org.country = patch.country
  entry.org.settings = { ...entry.org.settings, ...(patch.settings ?? {}) }
  return entry.org
}

/** Leaving or deleting the active organisation: the session moves to the next one, if any. */
export function dropActiveOrg(token: string | undefined) {
  const account = accountOf(token)
  account.orgs = account.orgs.filter((held) => held.org.id !== account.activeOrgId)
  account.activeOrgId = account.orgs[0]?.org.id ?? ''
}

export function setOwnRole(token: string | undefined, role: Role) {
  const account = accountOf(token)
  const entry = account.orgs.find((held) => held.org.id === account.activeOrgId)
  if (entry) entry.role = role
}

export function deleteAccount(token: string | undefined) {
  const info = sessionInfo(token)
  store.accounts.delete(info.user.email)
  for (const [key, session] of store.sessions) if (session.email === info.user.email) store.sessions.delete(key)
}

export function logoutAll(token: string | undefined) {
  const info = sessionInfo(token)
  for (const [key, session] of store.sessions) if (session.email === info.user.email) store.sessions.delete(key)
}
