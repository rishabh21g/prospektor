import type { ErrorEnvelope } from '@/lib/types/api'

export const UNREACHABLE_MESSAGE = 'Prospektor cannot reach its server. Try again.'

/** A failed API call, normalised from the error envelope (api-v2.md §2). */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly fields: Record<string, string>
  readonly details: Record<string, unknown>
  readonly requestId: string | null
  /** Seconds to wait, from Retry-After on a 429. */
  readonly retryAfter: number | null

  constructor(init: {
    status: number
    code: string
    message: string
    fields?: Record<string, string> | null
    details?: Record<string, unknown> | null
    requestId?: string | null
    retryAfter?: number | null
  }) {
    super(init.message)
    this.name = 'ApiError'
    this.status = init.status
    this.code = init.code
    this.fields = init.fields ?? {}
    this.details = init.details ?? {}
    this.requestId = init.requestId ?? null
    this.retryAfter = init.retryAfter ?? null
  }
}

/** The API answered and said no (below 500): the same request will get the same answer. */
export const isRefusal = (error: unknown) => error instanceof ApiError && error.status < 500

export function unreachable(status = 502): ApiError {
  return new ApiError({ status, code: 'upstream_unavailable', message: UNREACHABLE_MESSAGE })
}

/* Errors any call can get (api-v2.md §2), said once here so every screen says them the same way.
   `unauthenticated` is not in the list: the client goes to sign-in instead (lib/client/api.ts). */
const COMMON_MESSAGES: Record<string, string> = {
  csrf_failed: 'This page is out of date. Reload it and try again.',
  idempotency_key_reuse: 'This was already sent with different details. Reload the page and try again.',
  idempotency_in_progress: 'This is already under way. Give it a moment before trying again.',
}

function isEnvelope(body: unknown): body is ErrorEnvelope {
  if (typeof body !== 'object' || body === null) return false
  const error = (body as { error?: unknown }).error
  return typeof error === 'object' && error !== null && typeof (error as { code?: unknown }).code === 'string'
}

/** Retry-After is seconds or an HTTP date; anything unreadable is treated as absent. */
export function retryAfterSeconds(header: string | null, now = Date.now()): number | null {
  if (!header) return null
  const seconds = Number(header)
  if (Number.isFinite(seconds)) return Math.max(0, Math.ceil(seconds))
  const at = Date.parse(header)
  return Number.isNaN(at) ? null : Math.max(0, Math.ceil((at - now) / 1000))
}

/** Turns a non-2xx response into an ApiError. A 5xx may carry no JSON at all. */
export async function errorFromResponse(response: Response): Promise<ApiError> {
  const body: unknown = await response.json().catch(() => null)
  const requestId = response.headers.get('x-request-id')
  const retryAfter = retryAfterSeconds(response.headers.get('retry-after'))
  if (isEnvelope(body)) {
    const { code, message, fields, details, request_id } = body.error
    return new ApiError({ status: response.status, code, message: COMMON_MESSAGES[code] ?? message, fields, details, requestId: request_id ?? requestId, retryAfter })
  }
  // The API always sends the envelope, so a bare 5xx came from whatever sits in front of it:
  // Traefik answers 502 to 504, and the Next.js rewrite answers 500 when the backend is down.
  if (response.status >= 500) return unreachable(response.status)
  return new ApiError({
    status: response.status,
    code: 'bad_request',
    message: 'Something went wrong. Try again.',
    requestId,
    retryAfter,
  })
}
