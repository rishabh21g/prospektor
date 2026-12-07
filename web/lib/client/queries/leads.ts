'use client'

import { keepPreviousData, useInfiniteQuery, useQuery, type InfiniteData } from '@tanstack/react-query'
import { getLead, listLeads } from '@/lib/client/resources'
import { viewKey, type LeadsView } from '@/lib/filters'
import type { Lead, LeadDetail, LeadsPage } from '@/lib/types/api'
import { useOrgId } from './search'

/** As many as the API gives in one page: fewer round trips while the person scrolls. */
export const PAGE_SIZE = 200

export const leadsKey = (orgId: string | null, searchId: string | undefined, view: LeadsView) => ['leads', orgId, { search: searchId ?? null, view: viewKey(view) }] as const

/**
 * The rows of one view, a cursor page at a time. The view is part of the key, so an answer to
 * an older filter is stored under that filter and can never be shown for the current one, and
 * its request is aborted when the view changes.
 */
export function useLeads(searchId: string | undefined, view: LeadsView, options: { enabled: boolean; initial?: LeadsPage }) {
  const orgId = useOrgId()
  return useInfiniteQuery<LeadsPage, Error, InfiniteData<LeadsPage, string | null>, ReturnType<typeof leadsKey>, string | null>({
    queryKey: leadsKey(orgId, searchId, view),
    queryFn: ({ pageParam, signal }) => listLeads({ searchId, ...view, cursor: pageParam, limit: PAGE_SIZE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: options.enabled,
    initialData: options.initial ? { pages: [options.initial], pageParams: [null] } : undefined,
    placeholderData: keepPreviousData,
    // Coming back to the tab would re-read every page loaded so far, one after another, and swap
    // thousands of rows under the reader. The stream and the actions here refresh what changes.
    refetchOnWindowFocus: false,
  })
}

/** The exact count, asked for separately so the rows never wait for it. */
export function useLeadsTotal(searchId: string | undefined, view: LeadsView, enabled: boolean) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: ['leads-total', orgId, { search: searchId ?? null, view: viewKey({ filter: view.filter, sort: null }) }],
    queryFn: ({ signal }) => listLeads({ searchId, filter: view.filter, sort: null, limit: 1, includeTotal: true }, signal).then((page) => page.total ?? null),
    enabled,
  })
}

export function useLead(id: string | null, fromRow?: Lead) {
  const orgId = useOrgId()
  return useQuery<LeadDetail>({
    queryKey: ['lead', orgId, id],
    queryFn: ({ signal }) => getLead(id!, signal),
    enabled: id !== null,
    // The header renders at once from the row already in memory.
    placeholderData: fromRow ? { ...fromRow, activity: { searches: [], lists: [], pushes: [] } } : undefined,
  })
}
