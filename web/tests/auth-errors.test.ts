import { describe, expect, it } from 'vitest'
import { ApiError, errorFromResponse, retryAfterSeconds } from '../lib/api-error'
import { authProblem, waitText } from '../lib/auth-errors'
import { emailProblem, newPasswordProblem } from '../lib/validate'

const envelope = (status: number, code: string, extra: object = {}, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify({ error: { code, message: 'server words', request_id: 'req_1', ...extra } }), { status, headers })

describe('errorFromResponse', () => {
  it('reads the envelope and Retry-After', async () => {
    const error = await errorFromResponse(envelope(429, 'rate_limited', {}, { 'Retry-After': '180' }))
    expect(error).toMatchObject({ status: 429, code: 'rate_limited', requestId: 'req_1', retryAfter: 180 })
  })

  it('treats a bodiless 502 as an unreachable server', async () => {
    const error = await errorFromResponse(new Response('<html>Bad gateway</html>', { status: 502 }))
    expect(error.code).toBe('upstream_unavailable')
  })

  it('reads Retry-After given as a date', () => {
    expect(retryAfterSeconds('Sun, 04 Oct 2026 10:01:00 GMT', Date.parse('2026-10-04T10:00:00Z'))).toBe(60)
    expect(retryAfterSeconds('soon')).toBeNull()
  })
})

describe('authProblem', () => {
  it('does not say which credential was wrong', async () => {
    const problem = authProblem(await errorFromResponse(envelope(401, 'invalid_credentials')), 'login')
    expect(problem.form).toBe('That email and password do not match.')
    expect(problem.fields).toEqual({})
  })

  it('puts a taken email under the field and offers sign-in', async () => {
    const problem = authProblem(await errorFromResponse(envelope(409, 'email_taken')), 'signup')
    expect(problem.fields.email).toBe('That email already has an account.')
    expect(problem.offer).toBe('sign-in')
  })

  it('puts a weak password under the password field', async () => {
    const problem = authProblem(await errorFromResponse(envelope(422, 'weak_password', { fields: { password: 'Too common.' } })), 'signup')
    expect(problem.fields.password).toBe('Too common.')
  })

  it('locks the form for the retry period', async () => {
    const problem = authProblem(await errorFromResponse(envelope(429, 'rate_limited', {}, { 'Retry-After': '180' })), 'signup')
    expect(problem.lockSeconds).toBe(180)
    expect(problem.form).toBe('Too many accounts were created from this network. Try again in 3 minutes.')
  })

  it('offers a new link for a used or expired token', async () => {
    expect(authProblem(await errorFromResponse(envelope(422, 'invalid_token')), 'reset').offer).toBe('new-link')
  })

  it('says who a claimed key belongs to and that a server has no email, in plain words', async () => {
    const claimed = authProblem(await errorFromResponse(envelope(409, 'org_already_claimed')), 'signup')
    expect(claimed).toMatchObject({ form: 'That API key already belongs to an account. Sign in to it instead.', offer: 'sign-in' })
    expect(authProblem(await errorFromResponse(envelope(503, 'feature_unavailable')), 'verify').form).toBe('Email is not set up on this server, so no link can be sent.')
  })

  it('words the errors any call can get the same way everywhere', async () => {
    expect(authProblem(await errorFromResponse(envelope(403, 'csrf_failed', { details: { reason: 'origin' } })), 'login').form).toBe('This page is out of date. Reload it and try again.')
    expect((await errorFromResponse(envelope(422, 'idempotency_key_reuse'))).message).toMatch(/already sent with different details/)
    expect((await errorFromResponse(envelope(409, 'idempotency_in_progress'))).message).toMatch(/already under way/)
  })

  it('never shows a raw non-API error', () => {
    expect(authProblem(new TypeError('x is undefined'), 'login').form).toBe('Something went wrong. Try again.')
    expect(authProblem(new ApiError({ status: 500, code: 'internal', message: '' }), 'login').form).toBe('Something went wrong. Try again.')
  })
})

describe('client-side rules', () => {
  it('words waits in seconds, then minutes', () => {
    expect(waitText(1)).toBe('1 second')
    expect(waitText(45)).toBe('45 seconds')
    expect(waitText(61)).toBe('2 minutes')
  })

  it('checks an email only for shape', () => {
    expect(emailProblem(' sam@okafor.example ')).toBeNull()
    expect(emailProblem('sam')).not.toBeNull()
    expect(emailProblem('')).toBe('Enter your email address.')
  })

  it('counts password length as the server does', () => {
    expect(newPasswordProblem('123456789')).toMatch(/at least 10/)
    expect(newPasswordProblem('1234567890')).toBeNull()
    expect(newPasswordProblem('a'.repeat(129))).toMatch(/at most 128/)
  })
})
