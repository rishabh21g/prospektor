'use client'

/* Queries and mutations for the Data sources screen. Keys follow [resource, orgId, params]
   (web.md §4). A purge has no event stream, so its state is re-read while it runs. */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import * as sources from '@/lib/client/sources'
import { purgeRunning } from '@/lib/sources'
import type { SourcePatch } from '@/lib/types/sources'
import { useOrgId } from './search'

const PURGE_POLL_MS = 2000

export const sourcesKey = (orgId: string | null) => ['sources', orgId] as const
export const sourcePurgeKey = (orgId: string | null, name: string) => ['source-purge', orgId, name] as const

export function useSources() {
  const orgId = useOrgId()
  return useQuery({
    queryKey: sourcesKey(orgId),
    queryFn: ({ signal }) => sources.listSources(signal).then((page) => page.data),
    enabled: orgId !== null,
  })
}

/** What a purge would remove, and how the latest one went. Re-read every two seconds while one runs. */
export function useSourcePurge(name: string, enabled = true) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: sourcePurgeKey(orgId, name),
    queryFn: ({ signal }) => sources.getSourcePurge(name, signal),
    enabled: enabled && orgId !== null,
    refetchInterval: (query) => (purgeRunning(query.state.data) ? PURGE_POLL_MS : false),
  })
}

/** Every change to a source re-reads the list, and its purge counts with it. */
function useSourceChanged(name: string) {
  const client = useQueryClient()
  const orgId = useOrgId()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: sourcesKey(orgId) }),
      client.invalidateQueries({ queryKey: sourcePurgeKey(orgId, name) }),
    ])
}

export function useUpdateSource(name: string) {
  return useMutation({ mutationFn: (body: SourcePatch) => sources.updateSource(name, body), onSettled: useSourceChanged(name) })
}

export function useAcknowledgeSource(name: string) {
  return useMutation({ mutationFn: (version: string) => sources.acknowledgeSource(name, version), onSettled: useSourceChanged(name) })
}

export function useSaveSourceKey(name: string) {
  return useMutation({ mutationFn: (apiKey: string) => sources.saveSourceKey(name, apiKey), onSettled: useSourceChanged(name) })
}

export function useDeleteSourceKey(name: string) {
  return useMutation({ mutationFn: () => sources.deleteSourceKey(name), onSettled: useSourceChanged(name) })
}

/** A failed test can move the key to "needs attention", so the list is read again. */
export function useTestSource(name: string) {
  return useMutation({ mutationFn: () => sources.testSource(name), onSettled: useSourceChanged(name) })
}

/** One key per press of the button: pressing twice starts one purge. */
export function usePurgeSource(name: string) {
  return useMutation({ mutationFn: (idempotencyKey: string) => sources.purgeSource(name, idempotencyKey), onSettled: useSourceChanged(name) })
}
