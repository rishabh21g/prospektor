'use client'

/* Queries and mutations for the integrations screens. Keys follow [resource, orgId, params]
   (web.md §4). A send has no event stream, so it is re-read while it works (screens.md §11.3). */

import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type InfiniteData, type QueryClient } from '@tanstack/react-query'
import * as integrations from '@/lib/client/integrations'
import { canonicalJson } from '@/lib/idempotency'
import { runPollMs } from '@/lib/integrations'
import type { ExportSelection, Page } from '@/lib/types/api'
import type { ConnectionCreate, ConnectionPatch, Mapping, SyncItem, SyncRun } from '@/lib/types/integrations'
import { useOrgId } from './search'

const TEN_MINUTES = 10 * 60_000

export const providersKey = (orgId: string | null) => ['integrations', orgId] as const
export const connectionsKey = (orgId: string | null) => ['connections', orgId] as const
export const connectionKey = (orgId: string | null, id: string) => ['connection', orgId, id] as const
export const mappingsKey = (orgId: string | null, id: string) => ['mappings', orgId, id] as const
export const runsKey = (orgId: string | null) => ['sync-runs', orgId] as const
export const runKey = (orgId: string | null, id: string) => ['sync-run', orgId, id] as const
export const runItemsKey = (orgId: string | null, id: string) => ['sync-run-items', orgId, id] as const

const newKey = () => crypto.randomUUID()

function useInvalidate(...keys: (readonly unknown[])[]) {
  const client = useQueryClient()
  return () => Promise.all(keys.map((queryKey) => client.invalidateQueries({ queryKey })))
}

/** The tools this server offers. Empty when none is set up. */
export function useProviders(enabled = true) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: providersKey(orgId),
    queryFn: ({ signal }) => integrations.listProviders(signal).then((page) => page.data),
    enabled: enabled && orgId !== null,
    staleTime: TEN_MINUTES,
  })
}

export function useConnections(enabled = true) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: connectionsKey(orgId),
    queryFn: ({ signal }) => integrations.listConnections(signal).then((page) => page.data),
    enabled: enabled && orgId !== null,
  })
}

export function useConnection(id: string) {
  const orgId = useOrgId()
  return useQuery({ queryKey: connectionKey(orgId, id), queryFn: ({ signal }) => integrations.getConnection(id, signal), enabled: orgId !== null })
}

/** After connecting or reconnecting: every query that shows a connection or a send is read again. */
export function connectionsChanged(client: QueryClient, orgId: string | null) {
  return Promise.all([connectionsKey(orgId), ['connection', orgId], runsKey(orgId)].map((queryKey) => client.invalidateQueries({ queryKey })))
}

/** Connect a tool by pasting its key or webhook URL. A refusal changes nothing, so the same key is not sent twice. */
export function useCreateConnection() {
  const orgId = useOrgId()
  return useMutation({
    mutationFn: (body: ConnectionCreate) => integrations.createConnection(body, newKey()),
    onSettled: useInvalidate(connectionsKey(orgId), runsKey(orgId)),
  })
}

export function useUpdateConnection(id: string) {
  const orgId = useOrgId()
  return useMutation({
    mutationFn: (body: ConnectionPatch) => integrations.updateConnection(id, body),
    // A new secret sends the connection's waiting sends on, so they are read again too.
    onSettled: useInvalidate(connectionsKey(orgId), connectionKey(orgId, id), runsKey(orgId)),
  })
}

export function useDisconnect(id: string) {
  const orgId = useOrgId()
  return useMutation({
    mutationFn: () => integrations.deleteConnection(id),
    onSettled: useInvalidate(connectionsKey(orgId), connectionKey(orgId, id), mappingsKey(orgId, id)),
  })
}

/** A failed test can move the connection to "needs reconnecting", so the list is read again. */
export function useTestConnection(id: string) {
  const orgId = useOrgId()
  return useMutation({ mutationFn: () => integrations.testConnection(id), onSettled: useInvalidate(connectionsKey(orgId), connectionKey(orgId, id)) })
}

export function useMappings(id: string) {
  const orgId = useOrgId()
  return useQuery({ queryKey: mappingsKey(orgId, id), queryFn: ({ signal }) => integrations.getMappings(id, signal), enabled: orgId !== null })
}

export function useSaveMappings(id: string) {
  const orgId = useOrgId()
  return useMutation({ mutationFn: (mappings: Mapping[]) => integrations.putMappings(id, mappings), onSettled: useInvalidate(mappingsKey(orgId, id)) })
}

export function useResetMappings(id: string) {
  const orgId = useOrgId()
  return useMutation({ mutationFn: () => integrations.resetMappings(id), onSettled: useInvalidate(mappingsKey(orgId, id)) })
}

/** What a send of `selection` would do. Asked once per connection and selection; nothing is sent. */
export function usePushPreview(connectionId: string | null, selection: ExportSelection | null) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: ['push-preview', orgId, connectionId, selection ? canonicalJson(selection) : null],
    queryFn: ({ signal }) => integrations.previewPush(connectionId!, { selection: selection!, limit: 2 }, signal),
    enabled: orgId !== null && connectionId !== null && selection !== null,
    staleTime: 30_000,
    retry: false,
  })
}

export const RUNS_PAGE = 20

const anyWorking = (pages: Page<SyncRun>[] | undefined) =>
  (pages ?? []).flatMap((page) => page.data).reduce<number | false>((soonest, run) => {
    const every = runPollMs(run.status)
    return every === false ? soonest : soonest === false ? every : Math.min(soonest, every)
  }, false)

/** Sends, newest first, a cursor page at a time. Re-read while one of them is still working. */
export function useRuns(filter: { connection_id?: string; search_id?: string; status?: string } = {}) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<SyncRun>, Error, InfiniteData<Page<SyncRun>, string | null>, readonly unknown[], string | null>({
    queryKey: [...runsKey(orgId), filter],
    queryFn: ({ pageParam, signal }) => integrations.listRuns({ ...filter, cursor: pageParam, limit: RUNS_PAGE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: orgId !== null,
    refetchInterval: (query) => anyWorking(query.state.data?.pages),
  })
}

export const flatRuns = (data: InfiniteData<Page<SyncRun>> | undefined) => (data?.pages ?? []).flatMap((page) => page.data)

/** One send, re-read every 2 seconds until it ends. `seed` is the answer that started it. */
export function useRun(id: string | null, seed?: SyncRun) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: runKey(orgId, id ?? ''),
    queryFn: ({ signal }) => integrations.getRun(id!, signal),
    enabled: orgId !== null && id !== null,
    initialData: seed && seed.id === id ? seed : undefined,
    refetchInterval: (query) => runPollMs(query.state.data?.status),
  })
}

export const ITEMS_PAGE = 50

/** The records of a send, a cursor page at a time; `poll` re-reads them while the send works. */
export function useRunItems(id: string, status: string, poll: number | false) {
  const orgId = useOrgId()
  return useInfiniteQuery<Page<SyncItem>, Error, InfiniteData<Page<SyncItem>, string | null>, readonly unknown[], string | null>({
    queryKey: [...runItemsKey(orgId, id), { status }],
    queryFn: ({ pageParam, signal }) => integrations.listRunItems(id, { status: status || undefined, cursor: pageParam, limit: ITEMS_PAGE }, signal),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor ?? null,
    enabled: orgId !== null,
    placeholderData: keepPreviousData,
    refetchInterval: poll,
  })
}

/** Sends the failed and unconfirmed records again, as a new send. */
export function useRetryRun(id: string) {
  const orgId = useOrgId()
  return useMutation({ mutationFn: () => integrations.retryRun(id, newKey()), onSettled: useInvalidate(runsKey(orgId)) })
}

export function useCancelRun(id: string) {
  const orgId = useOrgId()
  return useMutation({ mutationFn: () => integrations.cancelRun(id), onSettled: useInvalidate(runsKey(orgId), runKey(orgId, id), runItemsKey(orgId, id)) })
}
