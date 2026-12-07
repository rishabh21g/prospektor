import { beforeAll, describe, expect, it } from 'vitest'
import { handle } from '../lib/mock/integrations'
import { DEMO_EMAIL, DEMO_PASSWORD, login, MockError } from '../lib/mock/store'
import type { Page } from '../lib/types/api'
import type { Connection, Mapping, PushPreview, SyncItem, SyncRun } from '../lib/types/integrations'

const none = new URLSearchParams()
let token = ''

const answer = (method: string, path: string, body: Record<string, unknown> = {}, query = none, key: string | null = null) => handle(method, path, body, query, token, key)
const call = <T>(method: string, path: string, body: Record<string, unknown> = {}, query = none, key: string | null = null) => answer(method, path, body, query, key)?.body as T

const connections = () => call<{ data: Connection[] }>('GET', 'connections').data
const working = () => connections().find((connection) => connection.status === 'active')!

describe('the mock integrations endpoints', () => {
  beforeAll(() => {
    token = login({ email: DEMO_EMAIL, password: DEMO_PASSWORD })
  })

  it('offers HubSpot, Apollo, Clay and the generic webhook, with working HubSpot and Apollo connections and one that needs reconnecting', () => {
    expect(call<{ data: { name: string }[] }>('GET', 'integrations').data.map((provider) => provider.name)).toEqual(['hubspot', 'apollo', 'clay', 'webhook'])
    expect(connections().map((connection) => `${connection.provider} ${connection.status}`).sort()).toEqual(['apollo active', 'hubspot active', 'hubspot needs_reauth'])
  })

  it('connects a pasted webhook, showing only the end of its URL, and refuses one that is not https', () => {
    const made = answer('POST', 'connections', { provider: 'webhook', label: 'Zapier', secret: { webhook_url: 'https://hooks.example.test/catch/9f2a', auth_token: 's' }, send_test: false })
    expect(made?.status).toBe(201)
    const connection = made?.body as Connection
    expect([connection.provider, connection.auth_kind, connection.credentials_hint]).toEqual(['webhook', 'webhook_url', '9f2a'])
    expect(() => answer('POST', 'connections', { provider: 'webhook', label: 'Bad', secret: { webhook_url: 'http://hooks.example.test/x' } })).toThrow(MockError)
    answer('DELETE', `connections/${connection.id}`)
  })

  it('pages past sends by cursor without repeating one, newest first', () => {
    const first = call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ limit: '20' }))
    expect(first.data).toHaveLength(20)
    const second = call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ limit: '20', cursor: first.next_cursor! }))
    expect(second.data.some((run) => first.data.some((seen) => seen.id === run.id))).toBe(false)
    expect(first.data[0].created_at >= first.data[1].created_at).toBe(true)
  })

  it('filters the records of a send by state', () => {
    const partial = call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ status: 'partial' })).data[0]
    expect(partial.failed_count).toBe(2)
    const failed = call<Page<SyncItem>>('GET', `sync-runs/${partial.id}/items`, {}, new URLSearchParams({ status: 'failed,unknown' })).data
    expect(failed.map((item) => item.status).sort()).toEqual(['failed', 'failed', 'unknown'])
    expect(failed.every((item) => item.external_url === null)).toBe(true)
  })

  it('refuses a mapping that switches off the field records are matched on', () => {
    const { id } = working()
    const rows = call<{ data: Mapping[] }>('GET', `connections/${id}/mappings`).data
    const broken = rows.map((row) => (row.target_field === 'prospektor_id' ? { ...row, enabled: false } : row))
    expect(() => answer('PUT', `connections/${id}/mappings`, { mappings: broken })).toThrowError(MockError)
    const saved = call<{ data: Mapping[] }>('PUT', `connections/${id}/mappings`, { mappings: rows.map((row) => (row.target_field === 'zip' ? { ...row, enabled: false } : row)) }).data
    expect(saved.find((row) => row.target_field === 'zip')).toMatchObject({ enabled: false, is_default: false })
    expect(call<{ data: Mapping[] }>('POST', `connections/${id}/mappings/reset`).data.every((row) => row.is_default && row.enabled)).toBe(true)
  })

  it('previews a send, starts it once per key, and finds the same records unchanged afterwards', () => {
    const { id } = working()
    const selection = { filter: {} }
    const before = call<PushPreview>('POST', `connections/${id}/pushes/preview`, { selection, limit: 2 })
    expect(before.total).toBeGreaterThan(0)
    expect(before.will_send).toBeGreaterThanOrEqual(before.total)
    expect(before.records).toHaveLength(2)
    expect(before.records[0].payload).toHaveProperty('prospektor_id')

    const started = call<SyncRun>('POST', `connections/${id}/pushes`, { selection }, none, 'key-1')
    expect(started.status).toBe('queued')
    expect(call<SyncRun>('POST', `connections/${id}/pushes`, { selection }, none, 'key-1').id).toBe(started.id)
    expect(() => answer('POST', `connections/${id}/pushes`, { selection: { ids: ['x'] } }, none, 'key-1')).toThrowError(MockError)

    const after = call<PushPreview>('POST', `connections/${id}/pushes/preview`, { selection })
    expect(after.will_send).toBeLessThan(before.will_send)
    expect(after.skipped[0]).toMatchObject({ reason: 'unchanged' })
  })

  it('cancels a send that is still working, once', () => {
    const { id } = working()
    const started = call<SyncRun>('POST', `connections/${id}/pushes`, { selection: { filter: {} } })
    expect(call<SyncRun>('POST', `sync-runs/${started.id}/cancel`).status).toBe('cancelled')
    expect(() => answer('POST', `sync-runs/${started.id}/cancel`)).toThrowError(MockError)
  })

  it('retries only a send that ended with something to send again', () => {
    const runs = call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ limit: '50' })).data
    const partial = runs.find((run) => run.status === 'partial')!
    const child = call<SyncRun>('POST', `sync-runs/${partial.id}/retry`)
    expect(child).toMatchObject({ parent_run_id: partial.id, trigger: 'retry' })
    expect(() => answer('POST', `sync-runs/${runs.find((run) => run.status === 'succeeded')!.id}/retry`)).toThrowError(MockError)
  })

  it('will not send through a connection that needs reconnecting until it is reconnected', () => {
    const broken = connections().find((connection) => connection.status === 'needs_reauth')!
    expect(() => answer('POST', `connections/${broken.id}/pushes/preview`, { selection: { filter: {} } })).toThrowError(MockError)
    const paused = call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ connection_id: broken.id })).data[0]
    expect(paused.status).toBe('paused')

    const back = answer('GET', 'integrations/hubspot/oauth/start', {}, new URLSearchParams({ connection_id: broken.id }))
    expect(back?.redirect).toBe(`/app/integrations/hubspot/callback?connection_id=${broken.id}`)
    expect(call<Connection>('GET', `connections/${broken.id}`).status).toBe('active')
    expect(call<SyncRun>('GET', `sync-runs/${paused.id}`).status).not.toBe('paused')
  })

  it('disconnects a connection and keeps its history', () => {
    const { id } = working()
    expect(answer('DELETE', `connections/${id}`)?.status).toBe(204)
    expect(connections().some((connection) => connection.id === id)).toBe(false)
    expect(() => answer('GET', `connections/${id}/mappings`)).toThrowError(MockError)
    expect(call<Page<SyncRun>>('GET', 'sync-runs', {}, new URLSearchParams({ connection_id: id })).data.length).toBeGreaterThan(0)
  })

  it('leaves routes it does not know to the rest of the mock', () => {
    expect(handle('GET', 'searches', {}, none, token)).toBeNull()
  })
})
