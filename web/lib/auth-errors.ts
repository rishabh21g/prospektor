/* Maps an API error on an auth form to what the screen says (docs/09-dashboard/screens.md §3).
   Pure: the form decides how to show it. The codes are the ones the auth operations declare in
   docs/api/openapi.json; errors any call can get are worded in lib/api-error.ts. */

import { ApiError } from '@/lib/api-error'

export type AuthForm = 'signup' | 'login' | 'forgot' | 'reset' | 'verify'

export interface AuthProblem {
  /** One sentence above the form. */
  form: string | null
  /** Messages under fields, by field name. */
  fields: { email?: string; password?: string }
  /** The form stays disabled this many seconds (429 with Retry-After). */
  lockSeconds: number | null
  /** A next step to offer beside the message. */
  offer: 'sign-in' | 'new-link' | null
  requestId: string | null
}

const DEFAULT_LOCK_SECONDS = 60

export function waitText(seconds: number): string {
  if (seconds < 60) return seconds === 1 ? '1 second' : `${seconds} seconds`
  const minutes = Math.ceil(seconds / 60)
  return minutes === 1 ? '1 minute' : `${minutes} minutes`
}

/** The sentence shown while a form is locked, re-read as the wait counts down. */
export function lockText(form: AuthForm, code: string, seconds: number): string {
  const wait = waitText(seconds)
  if (form === 'signup') return `Too many accounts were created from this network. Try again in ${wait}.`
  if (code === 'account_locked') return `Too many failed attempts. This account is locked for ${wait}.`
  return `Too many attempts. Try again in ${wait}.`
}

function fieldMessages(error: ApiError): AuthProblem['fields'] {
  const fields: AuthProblem['fields'] = {}
  if (error.fields.email) fields.email = error.fields.email
  const password = error.fields.password ?? error.fields.new_password
  if (password) fields.password = password
  return fields
}

export function authProblem(error: unknown, form: AuthForm): AuthProblem {
  const problem: AuthProblem = { form: null, fields: {}, lockSeconds: null, offer: null, requestId: null }
  if (!(error instanceof ApiError)) {
    return { ...problem, form: 'Something went wrong. Try again.' }
  }
  problem.requestId = error.requestId

  switch (error.code) {
    case 'invalid_credentials':
      // Never says which of the two was wrong.
      return { ...problem, form: 'That email and password do not match.' }
    case 'email_taken':
      return { ...problem, fields: { email: 'That email already has an account.' }, offer: 'sign-in' }
    case 'weak_password':
      return { ...problem, fields: { password: error.fields.password ?? error.message } }
    case 'invalid_token':
      return { ...problem, form: 'This link has expired.', offer: 'new-link' }
    case 'rate_limited':
    case 'account_locked': {
      const lockSeconds = error.retryAfter ?? DEFAULT_LOCK_SECONDS
      return { ...problem, form: lockText(form, error.code, lockSeconds), lockSeconds }
    }
    case 'signup_closed':
      return { ...problem, form: 'New accounts cannot be created at the moment.' }
    case 'invitation_email_mismatch':
      return { ...problem, form: 'This invitation was sent to a different email address.' }
    case 'org_already_claimed':
      return { ...problem, form: 'That API key already belongs to an account. Sign in to it instead.', offer: 'sign-in' }
    case 'feature_unavailable':
      return { ...problem, form: form === 'verify' || form === 'forgot' ? 'Email is not set up on this server, so no link can be sent.' : 'This is not available on this server.' }
    case 'validation_failed': {
      const fields = fieldMessages(error)
      return { ...problem, fields, form: Object.keys(fields).length ? null : error.message }
    }
    default:
      return { ...problem, form: error.message || 'Something went wrong. Try again.' }
  }
}
