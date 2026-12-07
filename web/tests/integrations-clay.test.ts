import { describe, expect, it } from 'vitest'
import { ApiError } from '../lib/api-error'
import {
  connectionProblem,
  connectProblemWords,
  contactPolicies,
  itemReasonWords,
  pastesUrl,
  runSentence,
  sendLabel,
  sendProblemWords,
  skipWords,
  webhookUse,
  webhookUseWords,
} from '../lib/integrations'
import type { SyncRun } from '../lib/types/integrations'

const clay = (settings: Record<string, unknown> = {}) => ({ provider: 'clay', auth_kind: 'webhook_url', label: 'Dentists', external_account_name: null, settings })

describe('a tool connected by its webhook URL', () => {
  it('is told from one that signs in at the tool, as a provider and as a connection', () => {
    expect(pastesUrl({ auth_kinds: ['webhook_url'] })).toBe(true)
    expect(pastesUrl({ auth_kinds: ['oauth2'] })).toBe(false)
    expect(pastesUrl({ auth_kind: 'webhook_url' })).toBe(true)
  })

  it('offers rows, not contacts, and a CRM is never offered a row per email', () => {
    expect(contactPolicies(clay()).options.map((option) => option.value)).toEqual(['company_only', 'row_per_email'])
    expect(contactPolicies(clay({ contact_policy: 'row_per_email' })).value).toBe('row_per_email')
    expect(contactPolicies(clay({ contact_policy: 'role_contact' })).value).toBe('company_only')
    const crm = contactPolicies({ auth_kind: 'oauth2', settings: {} })
    expect(crm.options.map((option) => option.value)).toEqual(['role_contact', 'all_emails', 'company_only'])
    expect(sendLabel(clay())).toBe('Send to Clay as rows')
  })

  it('counts the rows used, warns from 80%, and says what to do at the cap', () => {
    expect(webhookUse(clay())).toBeNull()
    expect(webhookUse(clay({ submissions_used: 10, submission_cap: 50_000, auto_delete: true }))).toBeNull()
    const early = webhookUse(clay({ submissions_used: 1204, submission_cap: 50_000 }))!
    expect([early.left, early.warn, early.full]).toEqual([48_796, false, false])
    expect(webhookUseWords(early, 'clay')).toBe('1,204 of 50,000 rows used on this webhook.')
    const late = webhookUse(clay({ submissions_used: 40_000, submission_cap: 50_000 }))!
    expect(late.warn).toBe(true)
    expect(webhookUseWords(late, 'clay')).toContain('10,000 left')
    const full = webhookUse(clay({ submissions_used: 50_000, submission_cap: 50_000 }))!
    expect(full.full).toBe(true)
    expect(webhookUseWords(full, 'clay')).toContain('paste its URL here')
  })

  it('asks for a new URL, not a sign-in, when the webhook stops working', () => {
    expect(connectionProblem({ status: 'needs_reauth', provider: 'clay', auth_kind: 'webhook_url', last_error_code: 'auth_expired' })).toContain('Paste a new one')
    expect(connectionProblem({ status: 'active', provider: 'clay', auth_kind: 'webhook_url', last_error_code: null })).toBeNull()
  })

  it('shows the API’s sentence about a refused URL, and names a URL that is connected already', () => {
    const refused = new ApiError({ status: 422, code: 'validation_failed', message: 'The request is not valid.', fields: { secret: 'That address is not on clay.com.' } })
    expect(connectProblemWords(refused, 'clay')).toBe('That address is not on clay.com.')
    expect(connectProblemWords(new ApiError({ status: 409, code: 'conflict', message: 'x' }), 'clay')).toBe('That Clay webhook is already connected here.')
  })

  it('explains a send that does not fit, a row sent before, and a row nobody can vouch for', () => {
    const over = new ApiError({ status: 409, code: 'conflict', message: 'This connection can take 2 more records and 3 are selected.', details: { remaining: 2, requested: 3 } })
    expect(sendProblemWords(over, 'clay')).toBe('This connection can take 2 more records and 3 are selected.')
    expect(sendProblemWords(new ApiError({ status: 409, code: 'conflict', message: 'x', details: { status: 'needs_reauth' } }), 'clay')).toContain('needs reconnecting')
    expect(skipWords({ reason: 'already_sent', count: 3 }, 'clay')).toBe('3 rows were sent to Clay before and will not be sent twice.')
    expect(itemReasonWords({ status: 'skipped', error_code: 'already_sent', error_message: null }, 'clay')).toContain('second row')
    expect(itemReasonWords({ status: 'unknown', error_code: 'network', error_message: null }, 'clay')).toContain('Look for it in your table')
    expect(itemReasonWords({ status: 'unknown', error_code: null, error_message: null }, 'hubspot')).toContain('safe')
    const paused = { status: 'paused', error_code: 'quota_exhausted', provider: 'clay' } as SyncRun
    expect(runSentence(paused)).toContain('paste its URL under Integrations')
  })
})
