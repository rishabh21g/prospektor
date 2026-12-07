import { describe, expect, it } from 'vitest'
import { ApiError } from '../lib/api-error'
import { addedWords, askWords, atLeast, canManage, deviceWords, grantableRoles, looksLikeEmail, needsPassword, originWords, reasonWords, splitValues } from '../lib/settings'

describe('roles', () => {
  it('ranks owner above admin above member', () => {
    expect(atLeast('owner', 'admin')).toBe(true)
    expect(atLeast('member', 'admin')).toBe(false)
    expect(atLeast(null, 'member')).toBe(false)
  })

  it('lets an admin hand out member and admin, and only an owner hand out owner', () => {
    expect(grantableRoles('member')).toEqual([])
    expect(grantableRoles('admin')).toEqual(['member', 'admin'])
    expect(grantableRoles('owner')).toEqual(['member', 'admin', 'owner'])
  })

  it('keeps admins away from owners', () => {
    expect(canManage('admin', 'member')).toBe(true)
    expect(canManage('admin', 'owner')).toBe(false)
    expect(canManage('owner', 'owner')).toBe(true)
    expect(canManage('member', 'member')).toBe(false)
  })
})

describe('splitValues', () => {
  it('splits on commas, semicolons and new lines, and drops repeats and blanks', () => {
    expect(splitValues(' a@x.example, b@x.example;\nkingsway.example\n\na@x.example ,')).toEqual(['a@x.example', 'b@x.example', 'kingsway.example'])
    expect(splitValues('   ')).toEqual([])
  })

  it('tells an email from other text', () => {
    expect(looksLikeEmail('sam@harbourline.example')).toBe(true)
    expect(looksLikeEmail('harbourline.example')).toBe(false)
  })
})

describe('wording', () => {
  it('says what an add or an import did', () => {
    expect(addedWords({ added: 412, already: 9, invalid: 3 })).toBe('412 added, 9 already there, 3 not valid')
    expect(addedWords({ added: 0, already: 0, invalid: 0 })).toBe('0 added')
  })

  it('says where a suppression entry came from', () => {
    expect(originWords({ origin: 'lead_action', provider: null })).toBe('Left out from a search')
    expect(originWords({ origin: 'integration', provider: 'hubspot' })).toBe('Unsubscribed in HubSpot')
    expect(originWords({ origin: 'integration', provider: null })).toBe('From a connected tool')
  })

  it('reads a device from a user agent', () => {
    expect(deviceWords('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36')).toBe('Chrome on macOS')
    expect(deviceWords('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile Safari/604.1')).toBe('Safari on iOS')
    expect(deviceWords('Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140.0 Safari/537.36 Edg/140.0')).toBe('Edge on Windows')
    expect(deviceWords('curl/8.4.0')).toBe('Unknown device')
    expect(deviceWords(null)).toBe('Unknown device')
  })

  it('names who to ask', () => {
    expect(askWords([])).toBe('')
    expect(askWords(['Priya Shah'])).toBe('Ask Priya Shah.')
    expect(askWords(['Priya Shah', 'Sam Okafor'])).toBe('Ask Priya Shah or Sam Okafor.')
  })
})

describe('errors', () => {
  it('says a rate limit with the wait the API gave', () => {
    expect(reasonWords(new ApiError({ status: 429, code: 'rate_limited', message: 'x', retryAfter: 12 }))).toBe('Too many requests. Try again in 12 seconds.')
    expect(reasonWords(new ApiError({ status: 429, code: 'rate_limited', message: 'x' }))).toBe('Too many requests. Try again shortly.')
    expect(reasonWords(new ApiError({ status: 409, code: 'conflict', message: 'Already there.' }))).toBe('Already there.')
  })

  it('knows when the API wants the password again', () => {
    expect(needsPassword(new ApiError({ status: 422, code: 'validation_failed', message: 'x', fields: { current_password: 'is required' } }))).toBe(true)
    expect(needsPassword(new ApiError({ status: 401, code: 'invalid_credentials', message: 'x' }))).toBe(true)
    expect(needsPassword(new ApiError({ status: 422, code: 'validation_failed', message: 'x', fields: { label: 'x' } }))).toBe(false)
  })
})
