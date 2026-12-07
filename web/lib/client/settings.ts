/* One typed function per endpoint the settings and usage screens call
   (docs/07-api/api-v2.md §4 to §6, §14 and §16). */

import { errorFromResponse, unreachable } from '@/lib/api-error'
import type { ExportJob, Org, Page, Role, User } from '@/lib/types/api'
import type {
  ApiKey,
  ApiKeyCreate,
  ApiKeyCreated,
  Invitation,
  InvitationCreated,
  LedgerEntry,
  Member,
  OrgDeleted,
  OrgPatch,
  SessionEntry,
  SuppressionAdded,
  SuppressionCheck,
  SuppressionEntry,
  SuppressionImported,
  Usage,
} from '@/lib/types/settings'
import { api } from './api'

function query(params: Record<string, string | number | boolean | undefined | null>) {
  const out = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== '') out.set(key, String(value))
  const text = out.toString()
  return text ? `?${text}` : ''
}

const id = encodeURIComponent

// Account (§4)
export const renameAccount = (name: string) => api<User>('/account', { method: 'PATCH', body: { name } })
export const changePassword = (body: { current_password: string; new_password: string }) =>
  api<void>('/auth/password/change', { method: 'POST', body })
export const deleteAccount = (currentPassword: string) => api<void>('/account', { method: 'DELETE', body: { current_password: currentPassword } })
export const listSessions = (signal?: AbortSignal) => api<{ data: SessionEntry[] }>('/auth/sessions', { signal })
export const revokeSession = (sessionId: string) => api<void>(`/auth/sessions/${id(sessionId)}`, { method: 'DELETE' })
export const signOutEverywhere = () => api<void>('/auth/logout-all', { method: 'POST' })

// Organisation and members (§5)
export const getOrg = (signal?: AbortSignal) => api<Org>('/org', { signal })
export const updateOrg = (body: OrgPatch) => api<Org>('/org', { method: 'PATCH', body })
export const deleteOrg = (body: { current_password: string; confirm_name: string }) => api<OrgDeleted>('/org', { method: 'DELETE', body })
export const listMembers = (params: { cursor?: string | null; limit?: number }, signal?: AbortSignal) =>
  api<Page<Member>>(`/org/members${query(params)}`, { signal })
export const changeRole = (userId: string, body: { role: Role; current_password?: string }) =>
  api<Member>(`/org/members/${id(userId)}`, { method: 'PATCH', body })
/** `me` leaves the organisation, in any role. */
export const removeMember = (userId: string) => api<void>(`/org/members/${id(userId)}`, { method: 'DELETE' })
export const listInvitations = (signal?: AbortSignal) => api<{ data: Invitation[] }>('/org/invitations', { signal })
/** Sending again for the same address replaces the pending invitation: that is "Resend". */
export const invite = (body: { email: string; role: Role }, idempotencyKey: string) =>
  api<InvitationCreated>('/org/invitations', { method: 'POST', body, idempotencyKey })
export const cancelInvitation = (invitationId: string) => api<void>(`/org/invitations/${id(invitationId)}`, { method: 'DELETE' })
export const exportEverything = (idempotencyKey: string) =>
  api<ExportJob>('/exports', { method: 'POST', body: { selection: { filter: {} }, format: 'csv' }, idempotencyKey })

// API keys (§6)
export const listApiKeys = (signal?: AbortSignal) => api<{ data: ApiKey[] }>('/api-keys', { signal })
export const createApiKey = (body: ApiKeyCreate, idempotencyKey: string) =>
  api<ApiKeyCreated>('/api-keys', { method: 'POST', body, idempotencyKey })
export const revokeApiKey = (keyId: string) => api<void>(`/api-keys/${id(keyId)}`, { method: 'DELETE' })

// Credits and usage (§16)
export interface LedgerParams {
  kind?: string | null
  actor_id?: string | null
  cursor?: string | null
  limit?: number
}
export const listLedger = (params: LedgerParams, signal?: AbortSignal) => api<Page<LedgerEntry>>(`/credits/ledger${query({ ...params })}`, { signal })
export const getUsage = (params: { from: string; to: string; metric?: string; group_by?: string }, signal?: AbortSignal) =>
  api<Usage>(`/usage${query(params)}`, { signal })

// Suppression (§14)
export interface SuppressionParams {
  /** An exact email or domain: matched by its hash, never returned. */
  value?: string
  kind?: string | null
  origin?: string | null
  cursor?: string | null
  limit?: number
}
export const listSuppression = (params: SuppressionParams, signal?: AbortSignal) =>
  api<Page<SuppressionEntry>>(`/suppression${query({ ...params })}`, { signal })
export const addSuppression = (values: string[]) =>
  api<SuppressionAdded>('/suppression', { method: 'POST', body: { entries: values.map((value) => ({ value })) } })
export const checkSuppression = (values: string[]) =>
  api<{ results: SuppressionCheck[] }>('/suppression/check', { method: 'POST', body: { values } })
export const removeSuppression = (entryId: number) => api<void>(`/suppression/${entryId}`, { method: 'DELETE' })

function csrfFromCookie(): string | null {
  const match = document.cookie.match(/(?:^|;\s*)pk_csrf=([^;]+)/)
  return match ? decodeURIComponent(match[1]) : null
}

/** The one multipart call in the app, so it does not go through `api()`, which sends JSON only. */
export async function importSuppression(file: File): Promise<SuppressionImported> {
  const body = new FormData()
  body.set('file', file)
  const headers: Record<string, string> = { Accept: 'application/json' }
  const token = csrfFromCookie()
  if (token) headers['X-CSRF-Token'] = token
  let response: Response
  try {
    response = await fetch('/api/v2/suppression/import', { method: 'POST', headers, body, credentials: 'same-origin', cache: 'no-store' })
  } catch {
    throw unreachable()
  }
  if (!response.ok) throw await errorFromResponse(response)
  return (await response.json()) as SuppressionImported
}
