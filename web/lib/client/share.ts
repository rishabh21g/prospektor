/* One typed function per share-link endpoint (docs/07-api/api-v2.md §22). */

import { ApiError, errorFromResponse, unreachable } from '@/lib/api-error'
import type { SharedResults, ShareLink, ShareLinkCreate, ShareLinkCreated, ShareTarget } from '@/lib/types/share'
import { api } from './api'

/** No idempotency key: a stored replay would keep the secret (api-v2.md §22). */
export const createShareLink = (body: ShareLinkCreate) => api<ShareLinkCreated>('/share-links', { method: 'POST', body })

export const listShareLinks = (target: ShareTarget, signal?: AbortSignal) =>
  api<{ data: ShareLink[] }>(`/share-links?${new URLSearchParams(target as Record<string, string>)}`, { signal })

export const revokeShareLink = (id: string) => api<void>(`/share-links/${encodeURIComponent(id)}`, { method: 'DELETE' })

/** The public read. Sent without cookies: whoever opens a link is a stranger, signed in or not,
    and a 401 or a sign-in redirect has no place on this page. */
export async function readShared(token: string, cursor: string | null, signal?: AbortSignal): Promise<SharedResults> {
  let response: Response
  try {
    response = await fetch('/api/v2/public/share-links/read', {
      method: 'POST',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify(cursor ? { token, cursor } : { token }),
      credentials: 'omit',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal,
    })
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === 'AbortError') throw cause
    throw unreachable()
  }
  if (!response.ok) throw await errorFromResponse(response)
  return (await response.json().catch(() => {
    throw new ApiError({ status: response.status, code: 'internal', message: 'The server sent a reply Prospektor could not read.' })
  })) as SharedResults
}
