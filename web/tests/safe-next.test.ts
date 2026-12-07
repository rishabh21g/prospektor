import { describe, expect, it } from 'vitest'
import { loginHref, safeNext } from '../lib/safe-next'

describe('safeNext', () => {
  it('keeps a relative path on our origin, with its query and hash', () => {
    expect(safeNext('/app/searches/srch_1?lead=lead_2#contacts')).toBe('/app/searches/srch_1?lead=lead_2#contacts')
  })

  it.each([
    ['absolute URL', 'https://evil.example/app'],
    ['protocol-relative', '//evil.example'],
    ['backslash host', '/\\evil.example'],
    ['backslash later', '/app\\..\\x'],
    ['tab that parsers strip', '/\t/evil.example'],
    ['newline', '/app\n'],
    ['scheme without slash', 'javascript:alert(1)'],
    ['no leading slash', 'app'],
    ['the API', '/api/v2/auth/logout'],
    ['empty', ''],
    ['too long', `/${'a'.repeat(3000)}`],
  ])('falls back for %s', (_name, value) => {
    expect(safeNext(value)).toBe('/app')
  })

  it('falls back for missing values', () => {
    expect(safeNext(null)).toBe('/app')
    expect(safeNext(undefined)).toBe('/app')
  })
})

describe('loginHref', () => {
  it('carries the page to return to', () => {
    expect(loginHref('/app/leads?q=dentist')).toBe('/login?next=%2Fapp%2Fleads%3Fq%3Ddentist')
  })

  it('drops an unsafe or default destination', () => {
    expect(loginHref('//evil.example')).toBe('/login')
    expect(loginHref('/app')).toBe('/login')
  })
})
