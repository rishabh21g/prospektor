import { beforeAll, describe, expect, it } from 'vitest'
import { handle as integrations } from '../lib/mock/integrations'
import { handle } from '../lib/mock/sources'
import { DEMO_EMAIL, DEMO_PASSWORD, login, MockError } from '../lib/mock/store'
import type { Connection } from '../lib/types/integrations'
import type { Source } from '../lib/types/sources'

let token = ''

const call = <T>(method: string, path: string, body: Record<string, unknown> = {}) => handle(method, path, body, token)?.body as T
const apollo = () => call<Source>('GET', 'sources/apollo')
const apolloConnection = () => (integrations('GET', 'connections', {}, new URLSearchParams(), token)?.body as { data: Connection[] }).data.find((connection) => connection.provider === 'apollo')!

describe('the mock Apollo source', () => {
  beforeAll(() => {
    token = login({ email: DEMO_EMAIL, password: DEMO_PASSWORD })
  })

  it('takes no key and cannot be turned on before it is linked', () => {
    expect(apollo()).toMatchObject({ credential_scope: 'org', credential_fields: [], connection: null, enabled: false })
    expect(() => handle('PUT', 'sources/apollo/credentials', { credentials: { api_key: 'k' } }, token)).toThrowError(MockError)
    expect(() => handle('PATCH', 'sources/apollo', { enabled: true }, token)).toThrowError(MockError)
  })

  it('links to an active Apollo connection only, and is on once linked', () => {
    expect(() => handle('PATCH', 'sources/apollo', { connection_id: 'conn_nope', enabled: true }, token)).toThrowError(MockError)
    const { id } = apolloConnection()
    const linked = call<Source>('PATCH', 'sources/apollo', { connection_id: id, enabled: true })
    expect(linked).toMatchObject({ enabled: true, status: 'ok', connection: { id, configured: true, status: 'active' } })
  })

  it('lets go of the connection when its link is removed, leaving the connection connected', () => {
    expect(handle('DELETE', 'sources/apollo/credentials', {}, token)?.status).toBe(204)
    expect(apollo()).toMatchObject({ connection: null, enabled: false })
    expect(apolloConnection().status).toBe('active')
  })
})
