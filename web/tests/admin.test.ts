import { afterEach, describe, expect, it, vi } from 'vitest'
import { membershipWords, parseAmount, reasonFits, userState } from '../components/admin/words'
import { createResetLink, disableUser, enableUser, grantCredits, listAdminOrgs, listAdminUsers } from '../lib/client/resources'

describe('admin words', () => {
  it('takes only a whole number of credits above zero', () => {
    expect(parseAmount(' 250 ')).toBe(250)
    for (const wrong of ['', '0', '-5', '2.5', '1e3', '1,000', 'ten', '1234567890']) expect(parseAmount(wrong)).toBeNull()
  })

  it('asks for a reason of 3 to 200 characters, not counting the spaces around it', () => {
    expect(reasonFits('  ok  ')).toBe(false)
    expect(reasonFits('pilot top-up')).toBe(true)
    expect(reasonFits('x'.repeat(201))).toBe(false)
  })

  it('says a disabled account is disabled whether or not its email is verified', () => {
    expect(userState({ disabled: true, email_verified: true })).toBe('Disabled')
    expect(userState({ disabled: false, email_verified: true })).toBe('Verified')
    expect(userState({ disabled: false, email_verified: false })).toBe('Not verified')
  })

  it('lists each organisation with the role held in it', () => {
    const memberships = [
      { org_id: 'org_1', org_name: 'Acme', role: 'owner' as const },
      { org_id: 'org_2', org_name: 'Beta', role: 'member' as const },
    ]
    expect(membershipWords({ memberships })).toBe('Acme (owner), Beta (member)')
    expect(membershipWords({ memberships: [] })).toBe('No organisation')
  })
})

describe('admin calls', () => {
  afterEach(() => vi.unstubAllGlobals())

  function capture() {
    const calls: { url: string; method: string; body: string | undefined; csrf: string | undefined }[] = []
    vi.stubGlobal('document', { cookie: 'pk_csrf=token-1' })
    vi.stubGlobal('fetch', async (url: string, init: { method: string; body?: string; headers: Record<string, string> }) => {
      calls.push({ url, method: init.method, body: init.body, csrf: init.headers['X-CSRF-Token'] })
      return new Response(JSON.stringify({ data: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
    })
    return calls
  }

  it('pages the two lists by cursor and leaves out an empty search', async () => {
    const calls = capture()
    await listAdminUsers({ q: 'ada@', limit: 50, cursor: null })
    await listAdminUsers({ q: '', limit: 50, cursor: 'c1' })
    await listAdminOrgs({ q: 'org_1' })
    expect(calls.map((call) => call.url)).toEqual(['/api/v2/admin/users?q=ada%40&limit=50', '/api/v2/admin/users?limit=50&cursor=c1', '/api/v2/admin/orgs?q=org_1'])
    expect(calls.every((call) => call.method === 'GET' && call.csrf === undefined)).toBe(true)
  })

  it('sends every change as a POST with the CSRF token, and the grant with its amount and reason', async () => {
    const calls = capture()
    await disableUser('usr_1')
    await enableUser('usr_1')
    await createResetLink('usr/1')
    await grantCredits('org_2', { amount: 250, reason: 'pilot top-up' })
    expect(calls.map((call) => call.url)).toEqual([
      '/api/v2/admin/users/usr_1/disable',
      '/api/v2/admin/users/usr_1/enable',
      '/api/v2/admin/users/usr%2F1/reset-link',
      '/api/v2/admin/orgs/org_2/credits',
    ])
    expect(calls.every((call) => call.method === 'POST' && call.csrf === 'token-1')).toBe(true)
    expect(calls.slice(0, 3).every((call) => call.body === undefined)).toBe(true)
    expect(JSON.parse(calls[3].body!)).toEqual({ amount: 250, reason: 'pilot top-up' })
  })
})
