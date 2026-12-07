'use client'

/* The session, capability flags and credit balance: read by the server for the first paint
   (the app layout), then kept fresh here. Keys follow [resource, orgId, params] (web.md §4). */

import { createContext, useContext } from 'react'
import { useQuery } from '@tanstack/react-query'
import { getCredits, getMeta, getSession } from '@/lib/client/auth'
import type { Credits, Meta, SessionInfo } from '@/lib/types/api'

export interface ShellSeed {
  session: SessionInfo
  meta: Meta
  credits: Credits | null
}

export const SeedContext = createContext<ShellSeed | null>(null)

function useSeed(): ShellSeed {
  const seed = useContext(SeedContext)
  if (!seed) throw new Error('The session hooks need the app layout above them.')
  return seed
}

export const sessionKey = ['session'] as const
export const metaKey = ['meta'] as const
export const creditsKey = (orgId: string | null) => ['credits', orgId] as const

export function useSession(): SessionInfo {
  const { session } = useSeed()
  return useQuery({ queryKey: sessionKey, queryFn: ({ signal }) => getSession(signal), initialData: session }).data
}

export function useMeta(): Meta {
  const { meta } = useSeed()
  return useQuery({ queryKey: metaKey, queryFn: ({ signal }) => getMeta(signal), initialData: meta, staleTime: 10 * 60_000 }).data
}

/** Null when the person has no organisation yet. */
export function useCredits(): Credits | null {
  const { credits } = useSeed()
  const orgId = useSession().org?.id ?? null
  const query = useQuery({
    queryKey: creditsKey(orgId),
    queryFn: ({ signal }) => getCredits(signal),
    initialData: credits ?? undefined,
    enabled: orgId !== null,
  })
  return query.data ?? null
}
