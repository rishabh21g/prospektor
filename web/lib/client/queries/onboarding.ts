'use client'

/* Queries for the first-run journey: starter searches, and the broader category offered when a
   search would find nothing. Keys are the ones the pickers use, so the answers are shared. */

import { useCallback } from 'react'
import { useQueries, useQueryClient } from '@tanstack/react-query'
import { getCategory, resolveRegions, searchCategories } from '@/lib/client/resources'
import { broaden, type StarterSearch } from '@/lib/search-draft'
import type { Category, RegionMatch } from '@/lib/types/api'
import { useCategoryLabels, useOrgId } from './search'

const TEN_MINUTES = 10 * 60_000

export interface ResolvedStarter {
  categoryId: string
  place: RegionMatch
}

/** Turns a starter's words into a real category and a real place; rejects when either is unknown. */
export function useResolveStarter(): (starter: StarterSearch) => Promise<ResolvedStarter> {
  const queryClient = useQueryClient()
  const orgId = useOrgId()
  return useCallback(
    async (starter) => {
      const [categories, places] = await Promise.all([
        queryClient.fetchQuery({
          queryKey: ['categories', orgId, { q: starter.word, area: null }],
          queryFn: ({ signal }) => searchCategories({ q: starter.word, limit: 1 }, signal).then((page) => page.data),
          staleTime: TEN_MINUTES,
        }),
        queryClient.fetchQuery({
          queryKey: ['regions', orgId, starter.place.toLowerCase()],
          queryFn: ({ signal }) => resolveRegions(starter.place, signal).then((page) => page.data),
          staleTime: TEN_MINUTES,
        }),
      ])
      const category = categories[0]
      const place = places[0]
      if (!category || !place) throw new Error('starter_not_found')
      // The form asks for a place by the name it holds; this is that answer already.
      queryClient.setQueryData(['regions', orgId, place.name.trim().toLowerCase()], [place])
      return { categoryId: category.id, place }
    },
    [queryClient, orgId],
  )
}

function useCategories(ids: string[], enabled: boolean): Map<string, Category> {
  const orgId = useOrgId()
  return useQueries({
    queries: ids.map((id) => ({
      queryKey: ['category', orgId, id],
      queryFn: ({ signal }: { signal: AbortSignal }) => getCategory(id, signal),
      staleTime: TEN_MINUTES,
      enabled,
    })),
    combine: (results) => new Map(results.flatMap((result) => (result.data ? [[result.data.id, result.data] as const] : []))),
  })
}

/** The chosen categories one level up, with their labels; null while unknown or when there is nothing broader. */
export function useBroaderCategories(ids: string[], enabled: boolean): { ids: string[]; labels: string[] } | null {
  const chosen = useCategories(ids, enabled)
  const parentIds = [...new Set([...chosen.values()].flatMap((category) => (category.parent_id ? [category.parent_id] : [])))]
  const parents = useCategories(parentIds, enabled)
  const wider = enabled ? broaden(ids, new Map([...chosen, ...parents])) : null
  const labels = useCategoryLabels(wider ?? [])
  return wider ? { ids: wider, labels } : null
}
