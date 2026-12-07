/* Browser calls to the backend: always the relative /api/v2 on the page's own origin,
   so the session cookie is first-party (ADR-0006). Mutations carry the CSRF header. */

import { ApiError, errorFromResponse, unreachable } from '@/lib/api-error'
import { loginHref } from '@/lib/safe-next'

const BASE = '/api/v2'
const MUTATING = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

let csrfToken: string | null = null

/** Called with SessionInfo.csrf_token whenever a session is read or created. */
export function setCsrfToken(token: string | null) {
  csrfToken = token
}

function csrfFromCookie(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)pk_csrf=([^;]+)/)
  return match ? decodeURIComponent(match[1]) : null
}

export interface ApiOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  /** Sent as JSON; the API accepts no other body type from a session (auth.md §7). */
  body?: unknown
  signal?: AbortSignal
  idempotencyKey?: string
  /** Auth forms handle their own 401 (wrong password) instead of being sent to sign in. */
  redirectOn401?: boolean
}

let redirecting = false

/** A 401 means the session ended: go to sign-in once and come back to this page. */
function redirectToLogin() {
  if (redirecting) return
  redirecting = true
  window.location.assign(loginHref(`${window.location.pathname}${window.location.search}`))
}

async function send(path: string, options: ApiOptions): Promise<Response> {
  const method = options.method ?? 'GET'
  const headers: Record<string, string> = { Accept: 'application/json' }
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  if (MUTATING.has(method)) {
    const token = csrfToken ?? csrfFromCookie()
    if (token) headers['X-CSRF-Token'] = token
  }
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
  try {
    return await fetch(`${BASE}${path}`, {
      method,
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      credentials: 'same-origin',
      cache: 'no-store',
      signal: options.signal,
    })
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') throw cause
    throw unreachable()
  }
}

/** The token of the session as it is now: the cookie the API set last, else a fresh read. */
async function refreshCsrfToken(): Promise<boolean> {
  const before = csrfToken
  csrfToken = csrfFromCookie()
  if (csrfToken && csrfToken !== before) return true
  const response = await send('/auth/session', {}).catch(() => null)
  if (!response?.ok) return false
  const session = (await response.json().catch(() => null)) as { csrf_token?: unknown } | null
  if (typeof session?.csrf_token !== 'string') return false
  csrfToken = session.csrf_token
  return true
}

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))

const IN_PROGRESS_TRIES = 5

export async function api<T>(path: string, options: ApiOptions = {}): Promise<T> {
  let response = await send(path, options)
  let csrfRetried = false
  let waited = 0

  while (!response.ok) {
    const error = await errorFromResponse(response)
    // The session was rotated in another tab: take its token and send the request once more.
    if (error.code === 'csrf_failed' && error.details.reason === 'token' && !csrfRetried) {
      csrfRetried = true
      if (await refreshCsrfToken()) {
        response = await send(path, options)
        continue
      }
    }
    // The first request with this key is still running: ask again, and its answer is replayed.
    if (error.code === 'idempotency_in_progress' && options.idempotencyKey && waited < IN_PROGRESS_TRIES) {
      waited += 1
      await wait(Math.min(5, error.retryAfter ?? 1) * 1000)
      response = await send(path, options)
      continue
    }
    if (error.status === 401 && error.code === 'unauthenticated' && options.redirectOn401 !== false) redirectToLogin()
    throw error
  }
  if (response.status === 204) return undefined as T
  return (await response.json().catch(() => {
    throw new ApiError({ status: response.status, code: 'internal', message: 'The server sent a reply Prospektor could not read.' })
  })) as T
}
