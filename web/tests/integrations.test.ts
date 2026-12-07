import { describe, expect, it } from 'vitest'
import { ApiError } from '../lib/api-error'
import {
  callbackErrorWords,
  connectionProblem,
  contactPolicyOf,
  defaultItemFilter,
  groupMappings,
  isKeyRow,
  itemReasonWords,
  itemStatusParam,
  mappingKey,
  mappingProblem,
  previewFields,
  previewSentence,
  runActionProblemWords,
  runCountsWords,
  runFraction,
  runPollMs,
  runSentence,
  sameMappings,
  sendLabel,
  sendProblemWords,
  skipWords,
  toolName,
  withMapping,
  writePolicyWords,
} from '../lib/integrations'
import type { Mapping, SyncRun } from '../lib/types/integrations'

const mapping = (over: Partial<Mapping>): Mapping => ({
  object_kind: 'company', target_field: 'name', target_label: null, target_type: 'string', source_field: 'name', constant_value: null,
  transform: 'none', write_policy: 'first_push_only', create_in_target: false, enabled: true, is_default: true, position: 0, ...over,
})

const run = (over: Partial<SyncRun>): SyncRun => ({
  id: 'sync_1', connection_id: 'conn_1', provider: 'hubspot', kind: 'push', trigger: 'manual', status: 'succeeded', search_id: null, list_id: null,
  parent_run_id: null, total_items: 0, created_count: 0, updated_count: 0, unchanged_count: 0, skipped_count: 0, failed_count: 0, batches_total: 0,
  batches_done: 0, provider_credits: 0, error_code: null, error_message: null, created_by: null, created_at: '2026-10-03T10:00:00Z', started_at: null,
  finished_at: null, ...over,
})

const conflict = (details?: Record<string, unknown>) => new ApiError({ status: 409, code: 'conflict', message: 'This run has already ended.', details })

describe('tool names', () => {
  it('writes a known tool as its owner does, and a missing one as "the tool"', () => {
    expect(toolName('hubspot')).toBe('HubSpot')
    expect(toolName('pipedrive')).toBe('Pipedrive')
    expect(toolName('')).toBe('the tool')
  })
})

describe('connections', () => {
  it('falls back to one contact per business when the stored policy is missing or unknown', () => {
    expect(contactPolicyOf({ settings: {} })).toBe('role_contact')
    expect(contactPolicyOf({ settings: { contact_policy: 'all_emails' } })).toBe('all_emails')
    expect(contactPolicyOf({ settings: { contact_policy: 'everything' as never } })).toBe('role_contact')
  })

  it('says nothing about a working connection and names the fix for a broken one', () => {
    expect(connectionProblem({ status: 'active', provider: 'hubspot', last_error_code: null })).toBeNull()
    expect(connectionProblem({ status: 'needs_reauth', provider: 'hubspot', last_error_code: 'auth_expired' })).toContain('Reconnect')
    expect(connectionProblem({ status: 'needs_reauth', provider: 'hubspot', last_error_code: 'missing_scope' })).toContain('every permission')
  })

  it('names what the send creates, and the account when there are several', () => {
    const connection = { provider: 'hubspot', settings: { contact_policy: 'company_only' as const }, external_account_name: 'Acme CRM', label: 'Acme' }
    expect(sendLabel(connection)).toBe('Send to HubSpot as companies')
    expect(sendLabel({ ...connection, settings: {} }, true)).toBe('Send to HubSpot (Acme CRM) as companies and contacts')
  })

  it('has a sentence for every way connecting can fail', () => {
    expect(callbackErrorWords('access_denied', 'hubspot')).toBe('HubSpot was not connected. Nothing was changed.')
    expect(callbackErrorWords('cancelled', 'hubspot')).toBe(callbackErrorWords('access_denied', 'hubspot'))
    expect(callbackErrorWords('different_account', 'hubspot')).toContain('different HubSpot account')
    expect(callbackErrorWords('something_new', 'hubspot')).toBe('HubSpot could not be connected.')
  })
})

describe('a send', () => {
  it('has no fraction until it is split into batches, then a clamped percent', () => {
    expect(runFraction({ batches_done: 0, batches_total: 0 })).toBeUndefined()
    expect(runFraction({ batches_done: 3, batches_total: 12 })).toBe(25)
    expect(runFraction({ batches_done: 13, batches_total: 12 })).toBe(100)
  })

  it('is re-read every 2 seconds while it works, slowly while it waits, and not once it ended', () => {
    expect(runPollMs('queued')).toBe(2000)
    expect(runPollMs('running')).toBe(2000)
    expect(runPollMs('paused')).toBeGreaterThan(2000)
    expect(runPollMs('partial')).toBe(false)
    expect(runPollMs(undefined)).toBe(false)
  })

  it('counts unchanged records as left out and drops the zero parts', () => {
    expect(runCountsWords(run({ created_count: 161 }))).toBe('161 created')
    expect(runCountsWords(run({ created_count: 1200, updated_count: 4, unchanged_count: 2, skipped_count: 1, failed_count: 2 }))).toBe('1,200 created, 4 updated, 3 left out, 2 failed')
  })

  it('says what happened in one sentence', () => {
    expect(runSentence(run({ status: 'queued' }))).toBe('Waiting to send to HubSpot.')
    expect(runSentence(run({ status: 'running', total_items: 1 }))).toBe('Sending 1 record to HubSpot.')
    expect(runSentence(run({ status: 'partial', created_count: 5, failed_count: 1 }))).toBe('Sent to HubSpot, and 1 record needs attention: 5 created, 1 failed.')
    expect(runSentence(run({ status: 'paused', error_code: 'auth_expired' }))).toContain('needs reconnecting')
    expect(runSentence(run({ status: 'paused', error_code: 'quota_exhausted' }))).toContain('by itself')
    expect(runSentence(run({ status: 'failed', error_code: 'weird', error_message: 'Portal is locked.' }))).toBe('The send to HubSpot failed. Portal is locked.')
  })

  it('explains each record that was left out or failed', () => {
    expect(itemReasonWords({ status: 'skipped', error_code: 'suppressed', error_message: null }, 'hubspot')).toBe('On your suppression list.')
    expect(itemReasonWords({ status: 'skipped', error_code: 'deleted_in_target', error_message: null }, 'hubspot')).toContain('Deleted in HubSpot')
    expect(itemReasonWords({ status: 'unchanged', error_code: null, error_message: null }, 'hubspot')).toContain('Nothing has changed')
    expect(itemReasonWords({ status: 'failed', error_code: 'invalid_value', error_message: 'x' }, 'hubspot')).toBe('HubSpot rejected one of the values.')
    expect(itemReasonWords({ status: 'unknown', error_code: null, error_message: null }, 'hubspot')).toContain('Sending it again is safe')
    expect(itemReasonWords({ status: 'created', error_code: null, error_message: null }, 'hubspot')).toBe('')
  })

  it('opens on what needs attention when anything failed', () => {
    expect(defaultItemFilter({ failed_count: 2 })).toBe('failed,unknown')
    expect(defaultItemFilter({ failed_count: 0 })).toBe('all')
    expect(itemStatusParam('all')).toBe('')
    expect(itemStatusParam('failed,unknown')).toBe('failed,unknown')
  })

  it('turns a refused retry or cancel into what the person can do', () => {
    expect(runActionProblemWords('cancel', conflict({ status: 'succeeded' }), 'hubspot')).toBe('This send has already finished.')
    expect(runActionProblemWords('retry', conflict({ status: 'running' }), 'hubspot')).toBe('This send has not finished yet.')
    expect(runActionProblemWords('retry', conflict({ status: 'needs_reauth' }), 'hubspot')).toBe('HubSpot needs reconnecting first.')
    expect(runActionProblemWords('retry', conflict(), 'hubspot')).toBe('There is nothing to send again.')
    expect(runActionProblemWords('retry', new Error('offline'), 'hubspot')).toContain('cannot reach')
  })
})

describe('the send dialog', () => {
  it('says how much will be sent and how much is left out', () => {
    expect(previewSentence({ total: 212, will_send: 380, skipped: [{ reason: 'suppressed', count: 3 }, { reason: 'unchanged', count: 2 }] }, 'hubspot')).toBe(
      '212 businesses: 380 records will be sent to HubSpot, 5 left out.',
    )
    expect(previewSentence({ total: 1, will_send: 1, skipped: [] }, 'hubspot')).toBe('1 business: 1 record will be sent to HubSpot.')
    expect(previewSentence({ total: 4, will_send: 0, skipped: [{ reason: 'unchanged', count: 4 }] }, 'hubspot')).toContain('Nothing would be sent')
    expect(previewSentence({ total: 0, will_send: 0, skipped: [] }, 'hubspot')).toBe('There are no businesses here to send.')
  })

  it('gives each reason for leaving something out in plain words', () => {
    expect(skipWords({ reason: 'suppressed', count: 1 }, 'hubspot')).toBe('1 business is on your suppression list.')
    expect(skipWords({ reason: 'unchanged', count: 12 }, 'hubspot')).toBe('12 records have not changed since the last send to HubSpot.')
    expect(skipWords({ reason: 'deleted_in_target', count: 2 }, 'hubspot')).toContain('deleted in HubSpot')
    expect(skipWords({ reason: 'some_new_reason', count: 2 }, 'hubspot')).toBe('2 records left out (some new reason).')
  })

  it('shows the first values of an example record and drops empty ones', () => {
    expect(previewFields({ payload: { name: 'Harbour Dental', phone: null, lat: 1.5, tags: ['a', 'b'], empty: '' } })).toEqual([
      { field: 'name', value: 'Harbour Dental' },
      { field: 'lat', value: '1.5' },
      { field: 'tags', value: '["a","b"]' },
    ])
    expect(previewFields({ payload: { a: 1, b: 2, c: 3 } }, 2)).toHaveLength(2)
  })

  it('explains why a send could not start', () => {
    const refused = (code: string, status = 409) => new ApiError({ status, code, message: 'raw' })
    expect(sendProblemWords(refused('conflict'), 'hubspot')).toBe('HubSpot needs reconnecting before anything can be sent.')
    expect(sendProblemWords(refused('search_not_ready'), 'hubspot')).toContain('still running')
    expect(sendProblemWords(refused('email_not_verified', 403), 'hubspot')).toContain('Confirm your email')
    expect(sendProblemWords(refused('other', 400), 'hubspot')).toBe('raw')
  })
})

describe('field mapping', () => {
  const key = mapping({ target_field: 'prospektor_id', source_field: 'prospektor_id', position: 0 })
  const email = mapping({ object_kind: 'contact', target_field: 'email', source_field: 'email', position: 2 })
  const name = mapping({ position: 1 })

  it('knows the rows records are matched on', () => {
    expect(isKeyRow(key)).toBe(true)
    expect(isKeyRow(email)).toBe(true)
    expect(isKeyRow(name)).toBe(false)
    // The primary email copied to a property of its own is not the key.
    expect(isKeyRow(mapping({ target_field: 'prospektor_primary_email', source_field: 'email' }))).toBe(false)
  })

  it('groups rows by kind of record, in stored order', () => {
    const groups = groupMappings([email, name, key])
    expect(groups.map((group) => group.kind)).toEqual(['company', 'contact'])
    expect(groups[0].rows.map((row) => row.target_field)).toEqual(['prospektor_id', 'name'])
  })

  it('catches what the API would refuse', () => {
    const sources = ['prospektor_id', 'name', 'email']
    expect(mappingProblem([key, name, email], sources)).toBeNull()
    expect(mappingProblem([{ ...key, enabled: false }], sources)).toContain('cannot be switched off')
    expect(mappingProblem([name, name], sources)).toContain('twice')
    expect(mappingProblem([{ ...name, source_field: 'nonsense' }], sources)).toContain('choose a Prospektor field')
    // The same target on a company and on a contact is two different fields.
    expect(mappingProblem([name, { ...name, object_kind: 'contact' }], sources)).toBeNull()
  })

  it('changes one row and can tell a changed set from an untouched one', () => {
    const rows = [key, name]
    const changed = withMapping(rows, mappingKey(name), { enabled: false })
    expect(changed[1].enabled).toBe(false)
    expect(changed[0]).toBe(key)
    expect(sameMappings(rows, changed)).toBe(false)
    expect(sameMappings(rows, withMapping(changed, mappingKey(name), { enabled: true }))).toBe(true)
  })

  it('says when a field is written', () => {
    expect(writePolicyWords('always')).toBe('Sent every time')
    expect(writePolicyWords('first_push_only', 'hubspot')).toBe('Sent only the first time, so edits in HubSpot are kept')
  })
})
