'use client'

/* Queries for the search screens. Keys follow [resource, orgId, params] (web.md §4), so one
   organisation's cached answers can never be shown to another, and an answer to an older
   question can never land under a newer one. */

import { useEffect, useState } from 'react'
import { keepPreviousData, useInfiniteQuery, useQueries, useQuery, type InfiniteData } from '@tanstack/react-query'
import { estimateSearch, getCategory, getSearch, listSearches, resolveRegions, searchCategories } from '@/lib/client/resources'
import { canonicalJson } from '@/lib/idempotency'
import { categoryWords } from '@/lib/format'
import type { CategoryMatch, Estimate, Page, Search, SearchRequest } from '@/lib/types/api'
import { useSession } from './session'

const TEN_MINUTES = 10 * 60_000

export const useOrgId = () => useSession().org?.id ?? null

/** The value, once it has stopped changing for `ms`. */
export function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value)
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(value), ms)
    return () => window.clearTimeout(timer)
  }, [value, ms])
  return settled
}

export const searchKey = (orgId: string | null, id: string) => ['search', orgId, id] as const
export const searchesKey = (orgId: string | null, limit: number) => ['searches', orgId, { limit }] as const

export function useSearch(id: string, initial?: Search) {
  const orgId = useOrgId()
  return useQuery({ queryKey: searchKey(orgId, id), queryFn: ({ signal }) => getSearch(id, signal), initialData: initial })
}

/** `pollWhile` re-reads the list every 5 seconds for as long as it says so (a search is running). */
export function useRecentSearches(limit: number, initial?: Search[], pollWhile?: (searches: Search[] | undefined) => boolean) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: searchesKey(orgId, limit),
    queryFn: ({ signal }) => listSearches({ limit }, signal).then((page) => page.data),
    initialData: initial,
    refetchInterval: pollWhile ? (query) => (pollWhile(query.state.data) ? 5000 : false) : false,
  })
}

export const HISTORY_PAGE = 50

/** Every search, newest first, a cursor page at a time. Polling re-reads the pages already shown. */
export function useSearchHistory(initial: Page<Search>, pollWhile: (searches: Search[]) => boolean) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<Search>, Error, InfiniteData<Page<Search>, string | null>, readonly unknown[], string | null>({
    queryKey: ['searches', orgId, { history: HISTORY_PAGE }],
    queryFn: ({ pageParam, signal }) => listSearches({ limit: HISTORY_PAGE, cursor: pageParam }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    initialData: { pages: [initial], pageParams: [null] },
    refetchInterval: (query) => (pollWhile((query.state.data?.pages ?? []).flatMap((page) => page.data)) ? 5000 : false),
  })
}

const ONE_HOUR = 60 * 60_000

/**
 * Category labels by id; an id stands in as words until its label arrives. The API has no way to
 * ask for several at once, so each distinct id costs one request: kept for an hour, used or not,
 * so a list of searches asks once and not again on every visit.
 */
export function useCategoryLabels(ids: string[]): string[] {
  const orgId = useOrgId()
  return useQueries({
    queries: ids.map((id) => ({ queryKey: ['category', orgId, id], queryFn: ({ signal }: { signal: AbortSignal }) => getCategory(id, signal), staleTime: ONE_HOUR, gcTime: ONE_HOUR })),
    combine: (results) => results.map((result, index) => result.data?.label ?? categoryWords(ids[index])),
  })
}

export function useCategorySearch(q: string, area: { lat: number; lng: number; radius_km: number | null } | null) {
  const orgId = useOrgId()
  const text = q.trim()
  return useQuery<CategoryMatch[]>({
    queryKey: ['categories', orgId, { q: text.toLowerCase(), area }],
    queryFn: ({ signal }) => searchCategories({ q: text, limit: 10, ...(area ?? {}) }, signal).then((page) => page.data),
    enabled: text.length >= 1,
    staleTime: TEN_MINUTES,
    placeholderData: keepPreviousData,
  })
}

export function useRegionSearch(q: string) {
  const orgId = useOrgId()
  const text = q.trim()
  return useQuery({
    queryKey: ['regions', orgId, text.toLowerCase()],
    queryFn: ({ signal }) => resolveRegions(text, signal).then((page) => page.data),
    enabled: text.length >= 3,
    staleTime: TEN_MINUTES,
    retry: false,
  })
}

/** The estimate for the form as it stands. The previous answer stays on screen while the next loads. */
export function useEstimate(request: SearchRequest | null) {
  const orgId = useOrgId()
  return useQuery<Estimate>({
    queryKey: ['estimate', orgId, request ? canonicalJson(request) : null],
    queryFn: ({ signal }) => estimateSearch(request!, signal),
    enabled: request !== null,
    placeholderData: keepPreviousData,
    staleTime: 60_000,
    retry: false,
  })
}
