import { describe, expect, it } from 'vitest'
import { apolloHourly, apolloPlanHint, apolloPlanOf, apolloPlanOptions } from '../lib/apollo'
import { itemReasonWords, runPausedWords, sendLabel, toolName } from '../lib/integrations'

describe('Apollo on the integrations screens', () => {
  it('is named as people write it and sends companies and contacts', () => {
    expect(toolName('apollo')).toBe('Apollo')
    expect(sendLabel({ provider: 'apollo', settings: {}, external_account_name: 'jo@acme.example', label: 'Acme' })).toBe('Send to Apollo as companies and contacts')
  })

  it('counts a connection on the Free plan until another is chosen', () => {
    expect(apolloPlanOf({ settings: {} })).toBe('free')
    expect(apolloPlanOf({ settings: { plan: 'organization' } })).toBe('organization')
    expect(apolloPlanOf({ settings: { plan: 'enterprise' } })).toBe('free')
  })

  it('says about how many businesses an hour each plan carries', () => {
    // 80% of the plan's requests an hour, two requests for a hundred businesses (apollo.md §6).
    expect(apolloHourly('free')).toBe(8000)
    expect(apolloHourly('basic')).toBe(16000)
    expect(apolloPlanOptions().map((option) => option.value)).toEqual(['free', 'basic', 'professional', 'organization'])
    expect(apolloPlanHint('free')).toContain('8,000 businesses an hour')
  })

  it('explains a record Apollo already had, one it never confirmed, and a contact held back', () => {
    expect(itemReasonWords({ status: 'unchanged', error_code: 'matched_existing', error_message: null }, 'apollo')).toBe('Already in Apollo. It was not changed.')
    expect(itemReasonWords({ status: 'unknown', error_code: null, error_message: null }, 'apollo')).toContain('it may be there twice')
    expect(itemReasonWords({ status: 'failed', error_code: 'missing_required', error_message: 'Its account was not written to Apollo, so the contact was held back.' }, 'apollo')).toContain(
      'held back',
    )
  })

  it('says a send waiting for an Apollo limit carries on by itself', () => {
    expect(runPausedWords({ error_code: 'quota_exhausted', provider: 'apollo' })).toContain('carries on by itself')
    const told = { error_code: 'quota_exhausted', provider: 'apollo', error_message: "Apollo's request limit is used up for now. It carries on at 14:00 UTC on 8 October." }
    expect(runPausedWords(told)).toBe('Apollo has reached its limit for now. The send carries on by itself at 14:00 UTC on 8 October.')
  })
})
