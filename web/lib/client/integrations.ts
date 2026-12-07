/* One typed function per integrations endpoint the dashboard calls (docs/07-api/api-v2.md §13). */

import type { ExportSelection, Page } from '@/lib/types/api'
import type {
  Connection,
  ConnectionCreate,
  ConnectionPatch,
  ConnectionTest,
  Mapping,
  Mappings,
  MappingsWithSources,
  Provider,
  PushCreate,
  PushPreview,
  SyncItem,
  SyncRun,
} from '@/lib/types/integrations'
import { api } from './api'

function query(params: Record<string, string | number | boolean | undefined | null>) {
  const out = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== '') out.set(key, String(value))
  const text = out.toString()
  return text ? `?${text}` : ''
}

const id = encodeURIComponent

export const listProviders = (signal?: AbortSignal) => api<{ data: Provider[] }>('/integrations', { signal })

/** A full-page navigation, not a fetch: the API answers 302 to the tool's consent page. */
export const oauthStartHref = (provider: string, connectionId?: string) =>
  `/api/v2/integrations/${id(provider)}/oauth/start${query({ connection_id: connectionId })}`

export const listConnections = (signal?: AbortSignal) => api<{ data: Connection[] }>('/connections', { signal })
export const getConnection = (connectionId: string, signal?: AbortSignal) => api<Connection>(`/connections/${id(connectionId)}`, { signal })
export const updateConnection = (connectionId: string, body: ConnectionPatch) =>
  api<Connection>(`/connections/${id(connectionId)}`, { method: 'PATCH', body })
/** Connect with a pasted key or webhook URL. The API checks it before anything is stored. */
export const createConnection = (body: ConnectionCreate, idempotencyKey: string) =>
  api<Connection>('/connections', { method: 'POST', body, idempotencyKey })
export const deleteConnection = (connectionId: string) => api<void>(`/connections/${id(connectionId)}`, { method: 'DELETE' })
export const testConnection = (connectionId: string) => api<ConnectionTest>(`/connections/${id(connectionId)}/test`, { method: 'POST' })

export const getMappings = (connectionId: string, signal?: AbortSignal) =>
  api<MappingsWithSources>(`/connections/${id(connectionId)}/mappings`, { signal })
/** The whole set replaces what is stored. */
export const putMappings = (connectionId: string, mappings: Mapping[]) =>
  api<Mappings>(`/connections/${id(connectionId)}/mappings`, { method: 'PUT', body: { mappings } })
export const resetMappings = (connectionId: string) => api<Mappings>(`/connections/${id(connectionId)}/mappings/reset`, { method: 'POST' })

export const previewPush = (connectionId: string, body: { selection: ExportSelection; limit?: number }, signal?: AbortSignal) =>
  api<PushPreview>(`/connections/${id(connectionId)}/pushes/preview`, { method: 'POST', body, signal })
export const createPush = (connectionId: string, body: PushCreate, idempotencyKey: string) =>
  api<SyncRun>(`/connections/${id(connectionId)}/pushes`, { method: 'POST', body, idempotencyKey })

export interface RunsParams {
  connection_id?: string
  search_id?: string
  list_id?: string
  /** One status, or several separated by commas. */
  status?: string
  cursor?: string | null
  limit?: number
}
export const listRuns = (params: RunsParams, signal?: AbortSignal) => api<Page<SyncRun>>(`/sync-runs${query({ ...params })}`, { signal })
export const getRun = (runId: string, signal?: AbortSignal) => api<SyncRun>(`/sync-runs/${id(runId)}`, { signal })

export interface ItemsParams {
  status?: string
  object_kind?: string
  cursor?: string | null
  limit?: number
}
export const listRunItems = (runId: string, params: ItemsParams, signal?: AbortSignal) =>
  api<Page<SyncItem>>(`/sync-runs/${id(runId)}/items${query({ ...params })}`, { signal })
export const retryRun = (runId: string, idempotencyKey: string) => api<SyncRun>(`/sync-runs/${id(runId)}/retry`, { method: 'POST', idempotencyKey })
export const cancelRun = (runId: string) => api<SyncRun>(`/sync-runs/${id(runId)}/cancel`, { method: 'POST' })
