import { describe, expect, it } from 'vitest'
import { linkStateWords, linkableConnections, linkedConnection, usesConnection } from '@/lib/source-links'
import type { Connection } from '@/lib/types/integrations'
import type { Source } from '@/lib/types/sources'

const apollo = (changes: Partial<Source> = {}): Source => ({
  name: 'apollo',
  label: 'Apollo',
  description: '',
  kind: 'live',
  capabilities: ['enrich_place'],
  credential_scope: 'org',
  credential_fields: [],
  available: true,
  default_enabled: false,
  enabled: false,
  settings: {},
  connection: null,
  acknowledgement: { required: false, version: null, text: null, current: false },
  status: 'unconfigured',
  licence: { name: 'Apollo Terms', url: 'https://example.test', resale: 'org_only' },
  ...changes,
})

const connection = (id: string, provider: string, status: Connection['status'] = 'active'): Connection => ({
  id, provider, label: `${provider} ${id}`, auth_kind: 'oauth2', status, capabilities: ['push'], external_account_id: null, external_account_name: null,
  scopes: [], credentials_hint: null, settings: {}, last_validated_at: null, last_used_at: null, last_error_code: null, last_error_at: null,
  created_by: null, created_at: '2026-12-01T00:00:00Z', disconnected_at: null,
})

const held = [connection('conn_1', 'apollo'), connection('conn_2', 'hubspot'), connection('conn_3', 'apollo', 'needs_reauth'), connection('conn_4', 'apollo')]

describe('a source on a connection', () => {
  it('is an organisation source with no key field', () => {
    expect(usesConnection(apollo())).toBe(true)
    expect(usesConnection(apollo({ credential_fields: [{ name: 'api_key', label: 'API key', secret: true }] }))).toBe(false)
    expect(usesConnection(apollo({ credential_scope: 'none' }))).toBe(false)
  })

  it('may be linked to the active connections of its own provider only', () => {
    expect(linkableConnections(apollo(), held).map((entry) => entry.id)).toEqual(['conn_1', 'conn_4'])
    expect(linkableConnections(apollo(), undefined)).toEqual([])
  })

  it('finds the connection it is linked to', () => {
    const linked = apollo({ connection: { id: 'conn_4', configured: true, status: 'active', hint: null } })
    expect(linkedConnection(linked, held)?.label).toBe('apollo conn_4')
    expect(linkedConnection(apollo(), held)).toBeUndefined()
  })

  it('says it is not linked rather than missing a key', () => {
    expect(linkStateWords(apollo())).toBe('Not linked yet')
    expect(linkStateWords(apollo({ connection: { id: 'conn_1', configured: true, status: 'active', hint: null }, enabled: true, status: 'ok' }))).toBe('On')
    expect(linkStateWords(apollo({ credential_fields: [{ name: 'api_key', label: 'API key', secret: true }] }))).toBe('No key yet')
  })
})
