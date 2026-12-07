/* One typed function per endpoint the journey screens call (docs/07-api/api-v2.md §7 to §11).
   Bodies and answers are the generated contract's types (lib/types/api.ts). */

import { leadsQuery } from '@/lib/filters'
import type {
  AdminOrg,
  AdminUser,
  BulkAction,
  BulkResult,
  Category,
  CategoryMatch,
  CategoryNode,
  DraftRequest,
  EmailDraft,
  Estimate,
  ExportCreate,
  ExportJob,
  IcpJob,
  GrantRequest,
  LeadDetail,
  LeadFilter,
  LeadSort,
  LeadsPage,
  Page,
  RegionMatch,
  ResetLink,
  Search,
  SearchRequest,
} from '@/lib/types/api'
import { api } from './api'

const query = (params: Record<string, string | number | undefined | null>) => {
  const out = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) if (value !== undefined && value !== null && value !== '') out.set(key, String(value))
  const text = out.toString()
  return text ? `?${text}` : ''
}

export const listSearches = (params: { limit?: number; cursor?: string | null; status?: string }, signal?: AbortSignal) =>
  api<Page<Search>>(`/searches${query(params)}`, { signal })

export const getSearch = (id: string, signal?: AbortSignal) => api<Search>(`/searches/${encodeURIComponent(id)}`, { signal })

export const estimateSearch = (body: SearchRequest, signal?: AbortSignal) =>
  api<Estimate>('/searches/estimate', { method: 'POST', body, signal })

export const startSearch = (body: SearchRequest, idempotencyKey: string) =>
  api<Search>('/searches', { method: 'POST', body, idempotencyKey })

export const startIcpFromSite = (url: string, idempotencyKey: string) =>
  api<IcpJob>('/ai/icp-from-site', { method: 'POST', body: { url }, idempotencyKey })

export const getIcpJob = (id: string, signal?: AbortSignal) => api<IcpJob>(`/ai/icp-from-site/${encodeURIComponent(id)}`, { signal })

export const cancelSearch = (id: string, keepResults: boolean) =>
  api<Search>(`/searches/${encodeURIComponent(id)}/cancel`, { method: 'POST', body: { keep_results: keepResults } })

export const searchEventsPath = (id: string) => `/api/v2/searches/${encodeURIComponent(id)}/events`

export interface LeadsRequest {
  /** Inside a search the rows come from /searches/{id}/leads, which is readable while it runs. */
  searchId?: string
  filter: LeadFilter
  sort: LeadSort | null
  cursor?: string | null
  limit?: number
  includeTotal?: boolean
}

/** The search is in the path there, and that route declares no `search_id` parameter. */
function withoutSearch(filter: LeadFilter): LeadFilter {
  const rest = { ...filter }
  delete rest.search_id
  return rest
}

export const listLeads = ({ searchId, filter, ...rest }: LeadsRequest, signal?: AbortSignal) =>
  searchId
    ? api<LeadsPage>(`/searches/${encodeURIComponent(searchId)}/leads${leadsQuery({ ...rest, filter: withoutSearch(filter) })}`, { signal })
    : api<LeadsPage>(`/leads${leadsQuery({ ...rest, filter })}`, { signal })

export const getLead = (id: string, signal?: AbortSignal) => api<LeadDetail>(`/leads/${encodeURIComponent(id)}`, { signal })

export const bulkLeads = (body: BulkAction, idempotencyKey: string) =>
  api<BulkResult>('/leads/bulk', { method: 'POST', body, idempotencyKey })

export const searchCategories = (
  params: { q: string; limit?: number; lat?: number; lng?: number; radius_km?: number | null },
  signal?: AbortSignal,
) => api<{ data: CategoryMatch[] }>(`/categories${query(params)}`, { signal })

export const categoryTree = (parent: string | null, signal?: AbortSignal) =>
  api<{ data: CategoryNode[] }>(`/categories/tree${query({ parent })}`, { signal })

export const getCategory = (id: string, signal?: AbortSignal) => api<Category>(`/categories/${encodeURIComponent(id)}`, { signal })

export const resolveRegions = (q: string, signal?: AbortSignal) =>
  api<{ data: RegionMatch[] }>(`/regions/resolve${query({ q, limit: 5 })}`, { signal })

export const createExport = (body: ExportCreate, idempotencyKey: string) =>
  api<ExportJob>('/exports', { method: 'POST', body, idempotencyKey })

export const getExport = (id: string, signal?: AbortSignal) => api<ExportJob>(`/exports/${encodeURIComponent(id)}`, { signal })

export const listExports = (params: { search_id?: string; limit?: number }, signal?: AbortSignal) =>
  api<Page<ExportJob>>(`/exports${query(params)}`, { signal })

export const exportDownloadPath = (id: string) => `/api/v2/exports/${encodeURIComponent(id)}/download`

/* Platform administration (api-v2.md §21). Every one of these is a 404 for anyone but a platform admin. */

export interface AdminListRequest {
  q?: string
  limit?: number
  cursor?: string | null
}

export const listAdminUsers = (params: AdminListRequest, signal?: AbortSignal) =>
  api<Page<AdminUser>>(`/admin/users${query({ ...params })}`, { signal })

export const listAdminOrgs = (params: AdminListRequest, signal?: AbortSignal) =>
  api<Page<AdminOrg>>(`/admin/orgs${query({ ...params })}`, { signal })

const adminUser = (id: string, action: 'disable' | 'enable' | 'reset-link') => `/admin/users/${encodeURIComponent(id)}/${action}`

export const disableUser = (id: string) => api<AdminUser>(adminUser(id, 'disable'), { method: 'POST' })

export const enableUser = (id: string) => api<AdminUser>(adminUser(id, 'enable'), { method: 'POST' })

/** The link is shown once: the server keeps only its hash. */
export const createResetLink = (id: string) => api<ResetLink>(adminUser(id, 'reset-link'), { method: 'POST' })

export const grantCredits = (orgId: string, body: GrantRequest) =>
  api<AdminOrg>(`/admin/orgs/${encodeURIComponent(orgId)}/credits`, { method: 'POST', body })

/** Drafts an email to one lead. Nothing is sent; a model draft is charged, a template is free. */
export const draftLead = (id: string, body: DraftRequest) =>
  api<EmailDraft>(`/leads/${encodeURIComponent(id)}/draft`, { method: 'POST', body })
