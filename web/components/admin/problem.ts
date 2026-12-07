import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'

export interface Problem {
  message: string
  requestId: string | null
  fields: Record<string, string>
}

/** What to say when an admin call fails. A 404 here means the account is not a platform admin. */
export function problemOf(error: unknown): Problem {
  if (!(error instanceof ApiError)) return { message: UNREACHABLE_MESSAGE, requestId: null, fields: {} }
  const message = error.code === 'not_found' ? 'That is not available. It may be gone, or this account is no longer an admin.' : error.message
  return { message, requestId: error.requestId, fields: error.fields }
}
