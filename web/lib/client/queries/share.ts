/* Query and mutation hooks for share links (api-v2.md §22). */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError } from '@/lib/api-error'
import { createShareLink, listShareLinks, readShared, revokeShareLink } from '@/lib/client/share'
import type { ShareLinkCreate, ShareTarget } from '@/lib/types/share'
import { useOrgId } from './search'

const linksKey = (orgId: string | null, target: ShareTarget) => ['share-links', orgId, target] as const

export function useShareLinks(target: ShareTarget, enabled: boolean) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: linksKey(orgId, target),
    queryFn: ({ signal }) => listShareLinks(target, signal).then((page) => page.data),
    enabled: enabled && orgId !== null,
  })
}

/** The answer holds the secret. It is returned to the caller and never written to the cache. */
export function useCreateShareLink(target: ShareTarget) {
  const orgId = useOrgId()
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: Omit<ShareLinkCreate, keyof ShareTarget>) => createShareLink({ ...target, ...body } as ShareLinkCreate),
    gcTime: 0,
    onSettled: () => client.invalidateQueries({ queryKey: linksKey(orgId, target) }),
  })
}

export function useRevokeShareLink(target: ShareTarget) {
  const orgId = useOrgId()
  const client = useQueryClient()
  return useMutation({ mutationFn: (id: string) => revokeShareLink(id), onSettled: () => client.invalidateQueries({ queryKey: linksKey(orgId, target) }) })
}

/** The public page's rows, a page at a time. A link that opens nothing is not asked twice. */
export function useSharedResults(token: string) {
  return useInfiniteQuery({
    queryKey: ['shared', token],
    queryFn: ({ pageParam, signal }) => readShared(token, pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    retry: (failures, error) => failures < 1 && !(error instanceof ApiError && error.status < 500),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  })
}
