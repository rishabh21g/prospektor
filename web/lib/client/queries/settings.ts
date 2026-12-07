'use client'

/* Queries and mutations for the settings screens. Keys follow [resource, orgId, params]
   (web.md §4); a mutation invalidates the lists it changed, and the session when it changed
   what the shell shows (the person's name, the organisation's name or unit). */

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData } from '@tanstack/react-query'
import * as settings from '@/lib/client/settings'
import type { Page, Role } from '@/lib/types/api'
import type { ApiKeyCreate, Member, OrgPatch, SuppressionEntry } from '@/lib/types/settings'
import { useOrgId } from './search'
import { sessionKey } from './session'

export const orgKey = (orgId: string | null) => ['org', orgId] as const
export const membersKey = (orgId: string | null) => ['members', orgId] as const
export const invitationsKey = (orgId: string | null) => ['invitations', orgId] as const
export const apiKeysKey = (orgId: string | null) => ['api-keys', orgId] as const
/** Sessions belong to the person, not to an organisation. */
export const sessionsKey = ['sessions'] as const
export const suppressionKey = (orgId: string | null, filter?: SuppressionFilter) =>
  filter ? (['suppression', orgId, filter] as const) : (['suppression', orgId] as const)

const newKey = () => crypto.randomUUID()

/** Invalidates each key once the mutation has settled, whether it worked or not. */
function useInvalidate(...keys: (readonly unknown[])[]) {
  const client = useQueryClient()
  return () => Promise.all(keys.map((queryKey) => client.invalidateQueries({ queryKey })))
}

export function useOrg() {
  const orgId = useOrgId()
  return useQuery({ queryKey: orgKey(orgId), queryFn: ({ signal }) => settings.getOrg(signal), enabled: orgId !== null })
}

export function useUpdateOrg() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (body: OrgPatch) => settings.updateOrg(body), onSettled: useInvalidate(orgKey(orgId), sessionKey) })
}

export function useDeleteOrg() {
  return useMutation({ mutationFn: settings.deleteOrg })
}

export function useExportEverything() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: () => settings.exportEverything(newKey()), onSettled: useInvalidate(['exports', orgId]) })
}

const MEMBERS_PAGE = 100

/** Every member, a cursor page at a time; most organisations fit in the first. */
export function useMembers(enabled = true) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<Member>, Error, InfiniteData<Page<Member>, string | null>, ReturnType<typeof membersKey>, string | null>({
    queryKey: membersKey(orgId),
    queryFn: ({ pageParam, signal }) => settings.listMembers({ cursor: pageParam, limit: MEMBERS_PAGE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: enabled && orgId !== null,
  })
}

export const flatMembers = (data: InfiniteData<Page<Member>> | undefined) => (data?.pages ?? []).flatMap((page) => page.data)

export function useChangeRole() {
  const orgId = useOrgId()
  return useMutation({
    mutationFn: ({ userId, role, password }: { userId: string; role: Role; password?: string }) =>
      settings.changeRole(userId, { role, ...(password ? { current_password: password } : {}) }),
    // A transfer changes the viewer's own role, which the session carries.
    onSettled: useInvalidate(membersKey(orgId), sessionKey),
  })
}

export function useRemoveMember() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (userId: string) => settings.removeMember(userId), onSettled: useInvalidate(membersKey(orgId)) })
}

export function useLeaveOrg() {
  return useMutation({ mutationFn: () => settings.removeMember('me') })
}

export function useInvitations(enabled: boolean) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: invitationsKey(orgId),
    queryFn: ({ signal }) => settings.listInvitations(signal).then((page) => page.data),
    enabled: enabled && orgId !== null,
  })
}

export function useInvite() {
  const orgId = useOrgId()
  return useMutation({
    mutationFn: (body: { email: string; role: Role }) => settings.invite(body, newKey()),
    onSettled: useInvalidate(invitationsKey(orgId)),
  })
}

export function useCancelInvitation() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (id: string) => settings.cancelInvitation(id), onSettled: useInvalidate(invitationsKey(orgId)) })
}

export function useApiKeys(enabled: boolean) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: apiKeysKey(orgId),
    queryFn: ({ signal }) => settings.listApiKeys(signal).then((page) => page.data),
    enabled: enabled && orgId !== null,
  })
}

/** The answer holds the secret. It is returned to the caller and never written to the cache. */
export function useCreateApiKey() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (body: ApiKeyCreate) => settings.createApiKey(body, newKey()), gcTime: 0, onSettled: useInvalidate(apiKeysKey(orgId)) })
}

export function useRevokeApiKey() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (id: string) => settings.revokeApiKey(id), onSettled: useInvalidate(apiKeysKey(orgId)) })
}

export function useRenameAccount() {
  return useMutation({ mutationFn: (name: string) => settings.renameAccount(name), onSettled: useInvalidate(sessionKey) })
}

export function useChangePassword() {
  // Changing the password ends every other session.
  return useMutation({ mutationFn: settings.changePassword, onSettled: useInvalidate(sessionsKey) })
}

export function useDeleteAccount() {
  return useMutation({ mutationFn: (password: string) => settings.deleteAccount(password) })
}

export function useSessions() {
  return useQuery({ queryKey: sessionsKey, queryFn: ({ signal }) => settings.listSessions(signal).then((page) => page.data) })
}

export function useRevokeSession() {
  return useMutation({ mutationFn: (id: string) => settings.revokeSession(id), onSettled: useInvalidate(sessionsKey) })
}

export function useSignOutEverywhere() {
  return useMutation({ mutationFn: settings.signOutEverywhere })
}

export interface SuppressionFilter {
  kind: string | null
  origin: string | null
}

export const SUPPRESSION_PAGE = 50

/** The organisation's entries, newest first, a cursor page at a time. Values are never returned. */
export function useSuppression(filter: SuppressionFilter) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<SuppressionEntry>, Error, InfiniteData<Page<SuppressionEntry>, string | null>, readonly unknown[], string | null>({
    queryKey: suppressionKey(orgId, filter),
    queryFn: ({ pageParam, signal }) => settings.listSuppression({ ...filter, cursor: pageParam, limit: SUPPRESSION_PAGE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: orgId !== null,
    placeholderData: keepPreviousData,
  })
}

export function useAddSuppression() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (values: string[]) => settings.addSuppression(values), onSettled: useInvalidate(suppressionKey(orgId)) })
}

export function useImportSuppression() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (file: File) => settings.importSuppression(file), onSettled: useInvalidate(suppressionKey(orgId)) })
}

export function useCheckSuppression() {
  return useMutation({ mutationFn: (value: string) => settings.checkSuppression([value]).then((answer) => answer.results[0] ?? null) })
}

export function useRemoveSuppression() {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (id: number) => settings.removeSuppression(id), onSettled: useInvalidate(suppressionKey(orgId)) })
}
