import { beforeAll, describe, expect, it } from 'vitest'
import { handle } from '../lib/mock/settings'
import { DEMO_EMAIL, DEMO_PASSWORD, login, MockError } from '../lib/mock/store'
import type { ApiKeyCreated, LedgerEntry, SuppressionEntry } from '../lib/types/settings'

const none = new URLSearchParams()
let token = ''

const call = <T>(method: string, path: string, body: Record<string, unknown> = {}, query = none) => handle(method, path, body, query, token)?.body as T

describe('the mock settings endpoints', () => {
  beforeAll(() => {
    token = login({ email: DEMO_EMAIL, password: DEMO_PASSWORD })
  })

  it('pages the ledger by cursor without repeating an entry', () => {
    const first = call<{ data: LedgerEntry[]; next_cursor: string | null }>('GET', 'credits/ledger', {}, new URLSearchParams({ limit: '5' }))
    expect(first.data).toHaveLength(5)
    expect(first.next_cursor).not.toBeNull()
    const second = call<{ data: LedgerEntry[] }>('GET', 'credits/ledger', {}, new URLSearchParams({ limit: '5', cursor: first.next_cursor! }))
    expect(second.data.some((entry) => first.data.some((seen) => seen.id === entry.id))).toBe(false)
  })

  it('returns a new key once with its secret and lists it without', () => {
    const created = call<ApiKeyCreated>('POST', 'api-keys', { label: 'Test', scopes: ['read'] })
    expect(created.secret).toMatch(/^pk_live_/)
    const listed = call<{ data: Record<string, unknown>[] }>('GET', 'api-keys').data.find((key) => key.id === created.id)
    expect(listed).toBeDefined()
    expect(listed).not.toHaveProperty('secret')
    handle('DELETE', `api-keys/${created.id}`, {}, none, token)
    expect(call<{ data: { id: string }[] }>('GET', 'api-keys').data.some((key) => key.id === created.id)).toBe(false)
  })

  it('never returns a suppressed value, and finds it by asking', () => {
    const added = call<{ added: number; already_present: number; invalid: unknown[] }>('POST', 'suppression', { entries: [{ value: 'New@Quay.example' }, { value: 'not a value' }] })
    expect(added).toMatchObject({ added: 1, already_present: 0 })
    expect(added.invalid).toHaveLength(1)
    const rows = call<{ data: SuppressionEntry[] }>('GET', 'suppression').data
    expect(JSON.stringify(rows)).not.toContain('quay.example')
    const checked = call<{ results: { blocked: boolean; by: string | null }[] }>('POST', 'suppression/check', { values: ['new@quay.example', 'other@quay.example'] })
    expect(checked.results.map((result) => result.blocked)).toEqual([true, false])
  })

  it('refuses to remove the only owner', () => {
    expect(() => handle('DELETE', 'org/members/me', {}, none, token)).toThrowError(MockError)
  })

  it('leaves routes it does not know to the rest of the mock', () => {
    expect(handle('GET', 'searches', {}, none, token)).toBeNull()
  })
})
