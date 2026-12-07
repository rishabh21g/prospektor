import { describe, expect, it } from 'vitest'
import { capText, capsFrom, groupOf, hasSearchCap, purgeRunning, readyForSearch, searchCalls, searchSources, stateOf, statementParts } from '@/lib/sources'
import type { Source } from '@/lib/types/sources'

const google = (changes: Partial<Source> = {}): Source => ({
  name: 'google_places',
  label: 'Google Places',
  description: '',
  kind: 'live',
  capabilities: ['discover'],
  credential_scope: 'org',
  credential_fields: [{ name: 'api_key', label: 'API key', secret: true }],
  available: true,
  default_enabled: false,
  enabled: false,
  settings: {},
  connection: null,
  acknowledgement: { required: true, version: 'google-places-2026-10', text: 'One.\n\nTwo.\n\nI accept this risk.', current: false },
  status: 'unconfigured',
  licence: { name: 'Terms', url: 'https://example.test', resale: 'customer_risk' },
  ...changes,
})

const accepted = { required: true, version: 'google-places-2026-10', text: null, current: true }
const key = { id: 'conn_1', configured: true, status: 'active' as const, hint: 'wxyz' }

describe('a source on the page', () => {
  it('is listed in one of three groups', () => {
    expect(groupOf(google())).toBe('own_key')
    expect(groupOf(google({ available: false }))).toBe('unavailable')
    expect(groupOf(google({ credential_scope: 'none' }))).toBe('included')
  })

  it('shows its most pressing state', () => {
    expect(stateOf(google())).toBe('needs_acceptance')
    expect(stateOf(google({ acknowledgement: accepted }))).toBe('no_key')
    expect(stateOf(google({ acknowledgement: accepted, connection: key }))).toBe('off')
    expect(stateOf(google({ acknowledgement: accepted, connection: key, enabled: true, status: 'ok' }))).toBe('on')
    expect(stateOf(google({ acknowledgement: accepted, connection: { ...key, status: 'needs_reauth' }, status: 'error' }))).toBe('needs_attention')
    // A new statement version stops the source, key or no key.
    expect(stateOf(google({ connection: key, enabled: true }))).toBe('needs_acceptance')
  })
})

describe('the statement', () => {
  it("is the API's paragraphs, the last being what the owner ticks", () => {
    expect(statementParts('One.\n\nTwo.\n\nI accept this risk.')).toEqual({ paragraphs: ['One.', 'Two.'], accept: 'I accept this risk.' })
    expect(statementParts(null)).toEqual({ paragraphs: [], accept: '' })
  })
})

describe('the caps', () => {
  it('read from the settings and go back as numbers, an empty box removing one', () => {
    const text = capText({ max_calls_per_search: 40, max_usd_per_search: 1.5 })
    expect(text).toEqual({ max_calls_per_search: '40', max_usd_per_search: '1.5', max_calls_per_month: '' })
    expect(capsFrom(text)).toEqual({ max_calls_per_search: 40, max_usd_per_search: 1.5, max_calls_per_month: null })
  })

  it('refuse what is not a number, is negative, or is a fraction of a request', () => {
    const empty = capText({})
    expect(capsFrom({ ...empty, max_calls_per_search: 'many' })).toBeNull()
    expect(capsFrom({ ...empty, max_calls_per_search: '-1' })).toBeNull()
    expect(capsFrom({ ...empty, max_calls_per_search: '1.5' })).toBeNull()
    expect(capsFrom({ ...empty, max_usd_per_search: '0.5' })).not.toBeNull()
  })

  it('are needed per search before a search can name the source', () => {
    expect(hasSearchCap(google())).toBe(false)
    expect(hasSearchCap(google({ settings: { max_calls_per_month: 500 } }))).toBe(false)
    expect(hasSearchCap(google({ settings: { max_usd_per_search: 2 } }))).toBe(true)
  })
})

describe('a purge', () => {
  it('is running while it is queued or running', () => {
    const state = (status: 'queued' | 'running' | 'done' | 'failed') => ({ tagged_values: 0, tagged_leads: 0, last_purge: { id: 'purge_1', status, started_at: '2026-10-08T00:00:00Z' } })
    expect(purgeRunning(state('queued'))).toBe(true)
    expect(purgeRunning(state('running'))).toBe(true)
    expect(purgeRunning(state('done'))).toBe(false)
    expect(purgeRunning(undefined)).toBe(false)
  })
})

describe('a source in the new-search form', () => {
  const ready = google({ acknowledgement: accepted, connection: key, enabled: true, status: 'ok' })

  it('is offered only when the platform has it on, and usable only once accepted, keyed and switched on', () => {
    expect(searchSources([google(), google({ available: false })])).toHaveLength(1)
    expect(searchSources(undefined)).toEqual([])
    expect(readyForSearch(google())).toBe(false)
    expect(readyForSearch(google({ acknowledgement: accepted, connection: key }))).toBe(false)
    expect(readyForSearch(ready)).toBe(true)
  })

  it('always goes with a cap: the search may lower the organisation\'s, never raise it', () => {
    expect(searchCalls(ready, null)).toBe(10)
    expect(searchCalls(ready, 4)).toBe(4)
    const capped = google({ ...ready, settings: { max_calls_per_search: 30 } })
    expect(searchCalls(capped, null)).toBe(null)
    expect(searchCalls(capped, 50)).toBe(30)
    expect(searchCalls(google({ ...ready, settings: { max_usd_per_search: 2 } }), null)).toBe(null)
  })
})
