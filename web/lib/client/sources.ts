/* One typed function per source endpoint the dashboard calls (docs/07-api/api-v2.md §12). */

import type { Source, SourcePatch, SourcePurgeState, SourceTest } from '@/lib/types/sources'
import { api } from './api'

const at = (name: string, rest = '') => `/sources/${encodeURIComponent(name)}${rest}`

export const listSources = (signal?: AbortSignal) => api<{ data: Source[] }>('/sources', { signal })
export const updateSource = (name: string, body: SourcePatch) => api<Source>(at(name), { method: 'PATCH', body })

/** Owners only. `version` is the statement that was on screen when the box was ticked. */
export const acknowledgeSource = (name: string, version: string) =>
  api<Source>(at(name, '/acknowledge'), { method: 'POST', body: { accepted: true, acknowledgement_version: version } })

/** The key is tested by the API, sealed, and never sent back. */
export const saveSourceKey = (name: string, apiKey: string) =>
  api<Source>(at(name, '/credentials'), { method: 'PUT', body: { credentials: { api_key: apiKey } } })
export const deleteSourceKey = (name: string) => api<void>(at(name, '/credentials'), { method: 'DELETE' })
export const testSource = (name: string) => api<SourceTest>(at(name, '/test'), { method: 'POST' })

export const getSourcePurge = (name: string, signal?: AbortSignal) => api<SourcePurgeState>(at(name, '/purge'), { signal })
export const purgeSource = (name: string, idempotencyKey: string) =>
  api<{ purge_id: string }>(at(name, '/purge'), { method: 'POST', body: { confirm: true }, idempotencyKey })
