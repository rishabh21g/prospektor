/* Server-side calls to the backend over the internal network, with the visitor's
   cookie forwarded (docs/12-lld/web.md §5.3). Never cached: every answer is per-tenant. */

import 'server-only'
import { cookies, headers } from 'next/headers'
import { ApiError, errorFromResponse, unreachable } from '@/lib/api-error'
import { apiInternalUrl } from '@/lib/config'
import type { Credits, Meta, SessionInfo } from '@/lib/types/api'

const FORWARDED = ['x-forwarded-for', 'x-forwarded-proto', 'x-forwarded-host', 'user-agent'] as const

export async function apiFetch<T>(path: string, init: { signal?: AbortSignal } = {}): Promise<T> {
  const [cookieStore, incoming] = await Promise.all([cookies(), headers()])
  const outgoing: Record<string, string> = { Accept: 'application/json' }
  const cookie = cookieStore.toString()
  if (cookie) outgoing.Cookie = cookie
  for (const name of FORWARDED) {
    const value = incoming.get(name)
    if (value) outgoing[name] = value
  }

  let response: Response
  try {
    response = await fetch(`${apiInternalUrl()}/api/v2${path}`, { headers: outgoing, cache: 'no-store', signal: init.signal })
  } catch {
    throw unreachable()
  }
  if (!response.ok) throw await errorFromResponse(response)
  return (await response.json()) as T
}

/** The signed-in session, or null when there is none (no cookie, or the backend said 401). */
export async function readSession(): Promise<SessionInfo | null> {
  try {
    return await apiFetch<SessionInfo>('/auth/session')
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  }
}

export const readMeta = () => apiFetch<Meta>('/meta')

export const readCredits = () => apiFetch<Credits>('/credits')
