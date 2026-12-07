'use client'

/* Queries for the usage screen (api-v2.md §16). The balance itself is `useCredits` in session.ts. */

import { keepPreviousData, useInfiniteQuery, useQuery, type InfiniteData } from '@tanstack/react-query'
import { getUsage, listLedger } from '@/lib/client/settings'
import type { Page } from '@/lib/types/api'
import type { LedgerEntry } from '@/lib/types/settings'
import { USAGE_METRICS } from '@/lib/usage'
import { useOrgId } from './search'

export interface LedgerFilter {
  kind: string | null
  actor_id: string | null
}

export const LEDGER_PAGE = 25

export const ledgerKey = (orgId: string | null, filter: LedgerFilter) => ['ledger', orgId, filter] as const

/** The ledger, newest first, 25 entries at a time. The filter is in the key, so pages never mix. */
export function useLedger(filter: LedgerFilter) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<LedgerEntry>, Error, InfiniteData<Page<LedgerEntry>, string | null>, ReturnType<typeof ledgerKey>, string | null>({
    queryKey: ledgerKey(orgId, filter),
    queryFn: ({ pageParam, signal }) => listLedger({ ...filter, cursor: pageParam, limit: LEDGER_PAGE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: orgId !== null,
    placeholderData: keepPreviousData,
  })
}

const EXPORT_PAGE = 500
const EXPORT_PAGES = 40

/** Every entry of one filter, for the CSV. Stops at 20,000 rows; `complete` says whether that was all. */
export async function wholeLedger(filter: LedgerFilter, signal?: AbortSignal): Promise<{ entries: LedgerEntry[]; complete: boolean }> {
  const entries: LedgerEntry[] = []
  let cursor: string | null = null
  for (let page = 0; page < EXPORT_PAGES; page += 1) {
    const answer: Page<LedgerEntry> = await listLedger({ ...filter, cursor, limit: EXPORT_PAGE }, signal)
    entries.push(...answer.data)
    cursor = answer.next_cursor ?? null
    if (!cursor) return { entries, complete: true }
  }
  return { entries, complete: false }
}

/** The daily counters of one window: credits spent and the units that are charged for. */
export function useDailyUsage(range: { from: string; to: string }) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: ['usage', orgId, range],
    queryFn: ({ signal }) => getUsage({ ...range, metric: USAGE_METRICS, group_by: 'day' }, signal).then((usage) => usage.data),
    enabled: orgId !== null,
    staleTime: 60_000,
  })
}
