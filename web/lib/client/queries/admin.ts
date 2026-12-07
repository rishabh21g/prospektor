'use client'

/* Queries and mutations of the Admin section (api-v2.md §21). The lists span every organisation,
   so their keys carry no orgId: ['admin', resource, params]. */

import { keepPreviousData, useInfiniteQuery, useMutation, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { createResetLink, disableUser, enableUser, grantCredits, listAdminOrgs, listAdminUsers } from '@/lib/client/resources'
import type { AdminOrg, AdminUser, GrantRequest, Page } from '@/lib/types/api'

export const ADMIN_PAGE = 50

const USERS = ['admin', 'users'] as const
const ORGS = ['admin', 'orgs'] as const

type Pages<T> = InfiniteData<Page<T>, string | null>

/** Every user, newest first, a cursor page at a time. `q` is part of an email. */
export function useAdminUsers(q: string) {
  return useInfiniteQuery<Page<AdminUser>, Error, Pages<AdminUser>, readonly unknown[], string | null>({
    queryKey: [...USERS, { q }],
    queryFn: ({ pageParam, signal }) => listAdminUsers({ q, limit: ADMIN_PAGE, cursor: pageParam }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
  })
}

/** Every organisation, newest first. `q` is part of a name, or a whole organisation id. */
export function useAdminOrgs(q: string) {
  return useInfiniteQuery<Page<AdminOrg>, Error, Pages<AdminOrg>, readonly unknown[], string | null>({
    queryKey: [...ORGS, { q }],
    queryFn: ({ pageParam, signal }) => listAdminOrgs({ q, limit: ADMIN_PAGE, cursor: pageParam }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    placeholderData: keepPreviousData,
  })
}

export function useSetUserDisabled() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ id, disabled }: { id: string; disabled: boolean }) => (disabled ? disableUser(id) : enableUser(id)),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: USERS }),
  })
}

/** Nothing listed changes, so nothing is invalidated: the link itself is the answer. */
export function useResetLink() {
  return useMutation({ mutationFn: (id: string) => createResetLink(id) })
}

export function useGrantCredits() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ orgId, ...body }: GrantRequest & { orgId: string }) => grantCredits(orgId, body),
    // The admin's own organisation may be the one credited: its balance in the sidebar is re-read too.
    onSuccess: () => Promise.all([queryClient.invalidateQueries({ queryKey: ORGS }), queryClient.invalidateQueries({ queryKey: ['credits'] })]),
  })
}
