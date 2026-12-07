import { afterEach, describe, expect, it, vi } from 'vitest'
import { fileNameFrom } from '../lib/client/download'
import { listLeads } from '../lib/client/resources'

const page = () => new Response(JSON.stringify({ data: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })

describe('listLeads', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('never sends search_id as a parameter to /searches/{id}/leads, which declares none', async () => {
    const fetched = vi.fn<(url: string) => Promise<Response>>(async () => page())
    vi.stubGlobal('fetch', fetched)
    await listLeads({ searchId: 'srch_1', filter: { search_id: 'srch_1', has_email: true }, sort: null, limit: 1, includeTotal: true })
    expect(fetched.mock.calls[0][0]).toBe('/api/v2/searches/srch_1/leads?has_email=true&limit=1&include_total=true')
  })

  it('keeps search_id as a filter on /leads', async () => {
    const fetched = vi.fn<(url: string) => Promise<Response>>(async () => page())
    vi.stubGlobal('fetch', fetched)
    await listLeads({ filter: { search_id: 'srch_1' }, sort: '-score' })
    expect(fetched.mock.calls[0][0]).toBe('/api/v2/leads?search_id=srch_1&sort=-score')
  })
})

describe('fileNameFrom', () => {
  it('reads the quoted, bare and encoded forms of Content-Disposition', () => {
    expect(fileNameFrom('attachment; filename="dentists-sydney.csv"', 'x.csv')).toBe('dentists-sydney.csv')
    expect(fileNameFrom('attachment; filename=leads.jsonl', 'x.csv')).toBe('leads.jsonl')
    expect(fileNameFrom("attachment; filename*=UTF-8''caf%C3%A9s.csv", 'x.csv')).toBe('cafés.csv')
  })

  it('falls back when the header is absent', () => {
    expect(fileNameFrom(null, 'prospektor-exp_1.csv')).toBe('prospektor-exp_1.csv')
  })
})

describe('api', () => {
  afterEach(() => vi.unstubAllGlobals())

  const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
  const refused = (status: number, code: string, details?: object) => json(status, { error: { code, message: 'server words', details, request_id: 'req_1' } })

  it('takes the fresh CSRF token and repeats the request once when the token is stale', async () => {
    vi.stubGlobal('document', { cookie: '' })
    const calls: { url: string; token?: string }[] = []
    const answers = [refused(403, 'csrf_failed', { reason: 'token' }), json(200, { csrf_token: 'fresh' }), json(200, { matched: 1, affected: 1 })]
    vi.stubGlobal('fetch', async (url: string, init: { headers: Record<string, string> }) => {
      calls.push({ url, token: init.headers['X-CSRF-Token'] })
      return answers.shift()!
    })
    const { api, setCsrfToken } = await import('../lib/client/api')
    setCsrfToken('stale')
    await expect(api('/leads/bulk', { method: 'POST', body: {} })).resolves.toEqual({ matched: 1, affected: 1 })
    expect(calls).toEqual([
      { url: '/api/v2/leads/bulk', token: 'stale' },
      { url: '/api/v2/auth/session', token: undefined },
      { url: '/api/v2/leads/bulk', token: 'fresh' },
    ])
  })

  it('does not repeat a request refused for its origin', async () => {
    vi.stubGlobal('document', { cookie: '' })
    const fetched = vi.fn<(url: string) => Promise<Response>>(async () => refused(403, 'csrf_failed', { reason: 'origin' }))
    vi.stubGlobal('fetch', fetched)
    const { api } = await import('../lib/client/api')
    await expect(api('/leads/bulk', { method: 'POST', body: {} })).rejects.toMatchObject({ code: 'csrf_failed', message: 'This page is out of date. Reload it and try again.' })
    expect(fetched).toHaveBeenCalledTimes(1)
  })

  it('asks again with the same key while the first request is still running', async () => {
    vi.stubGlobal('document', { cookie: '' })
    const keys: string[] = []
    const answers = [new Response(JSON.stringify({ error: { code: 'idempotency_in_progress', message: 'x', request_id: 'r' } }), { status: 409, headers: { 'Retry-After': '0' } }), json(202, { id: 'srch_1' })]
    vi.stubGlobal('fetch', async (...[, init]: [string, { headers: Record<string, string> }]) => {
      keys.push(init.headers['Idempotency-Key'])
      return answers.shift()!
    })
    const { api } = await import('../lib/client/api')
    await expect(api('/searches', { method: 'POST', body: {}, idempotencyKey: 'k1' })).resolves.toEqual({ id: 'srch_1' })
    expect(keys).toEqual(['k1', 'k1'])
  })
})
