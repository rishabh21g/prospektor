import 'server-only'
import { cookies } from 'next/headers'
import { sessionCookieName } from '@/lib/config'
import type { Meta } from '@/lib/types/api'
import { readMeta, readSession } from './api'

/**
 * Whether the visitor already has a live session, for the public auth pages. The cookie's
 * presence is not enough: a stale cookie must still be able to reach the sign-in form.
 */
export async function signedIn(): Promise<boolean> {
  const jar = await cookies()
  if (!jar.has(sessionCookieName())) return false
  try {
    return (await readSession()) !== null
  } catch {
    return false
  }
}

/** Capability flags for a public page; null when the backend cannot be reached. */
export async function metaOrNull(): Promise<Meta | null> {
  try {
    return await readMeta()
  } catch {
    return null
  }
}

export const first = (value: string | string[] | undefined) => (Array.isArray(value) ? value[0] : value)
