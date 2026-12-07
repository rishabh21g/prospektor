/* The Prospektor HTTP API as the web app uses it. The contract is docs/api.md;
   fields the server may add later are optional here. */

/* Set NEXT_PUBLIC_PROSPEKTOR_API_URL at build time to point the Connect screen at a deployed API. */
export const DEFAULT_BASE_URL = (process.env.NEXT_PUBLIC_PROSPEKTOR_API_URL ?? '').trim().replace(/\/+$/, '') || 'http://127.0.0.1:8220'

export interface Session {
  baseUrl: string
  key: string
}

export interface Costs {
  per_lead: number
  per_scored_lead: number
  /** Present when the server can verify email addresses. */
  per_verified_email?: number
}

export interface Me {
  org_id: string
  org_name: string
  balance: number
  costs: Costs
}

export interface LedgerEntry {
  id: number
  org_id: string
  delta: number
  reason: string
  job_id: string | null
  created_at: string
}

export interface Usage {
  balance: number
  entries: LedgerEntry[]
}

export type JobStatus = 'queued' | 'running' | 'done' | 'failed'
export type Stage = 'queued' | 'discovering' | 'crawling' | 'checking_emails' | 'verifying' | 'scoring' | 'done' | 'failed'

export interface SearchParams {
  category: string
  region: string
  radius_km: number | null
  limit: number | null
  crawl: boolean
  min_confidence: number
  include_personal: boolean
  icp: string | null
  offer: string | null
  tone: string
  score_threshold: number
  verify?: boolean
  only_verified?: boolean
}

export interface SearchRequest {
  category: string
  region: string
  radius_km?: number | null
  limit?: number | null
  crawl?: boolean
  include_personal?: boolean
  icp?: string | null
  offer?: string | null
  tone?: string
  min_confidence?: number
  score_threshold?: number
  verify?: boolean
  only_verified?: boolean
}

export interface Progress {
  stage: Stage
  message: string | null
  crawl_total: number | null
  crawl_done: number | null
  crawl_cached: number | null
}

export interface Summary {
  region: string
  categories: string[]
  found: number
  after_dedupe: number
  with_website: number
  with_phone: number
  with_email: number
  phones_before_crawl: number
  emails_before_crawl: number
  crawl_statuses: Record<string, number>
  scored: number
  openers: number
  ai_failed: number
  ai_cost_usd: number
  verified?: number
  verified_cached?: number
  verify_failed?: number
}

export interface Job {
  id: string
  status: JobStatus
  params: SearchParams
  created_at: string
  started_at: string | null
  finished_at: string | null
  progress: Progress
  summary: Summary | null
  error: string | null
  org_id: string | null
  reserved: number
  spent: number | null
}

export interface Contact {
  value: string
  source: 'overture' | 'crawl' | (string & {})
  page: string | null
  confirmed: boolean
  kind: 'generic' | 'personal' | 'other' | (string & {}) | null
  mx: boolean | null
  /** ok | catch_all | invalid | disposable | unknown; absent or null when the verifier was not asked. */
  verification?: string | null
  /** ISO date the value was obtained. */
  fetched?: string | null
}

export interface IcpSignals {
  services?: string[]
  online_booking?: boolean | null
  multi_location?: boolean | null
  size?: string | null
  other?: string[]
}

export interface Lead {
  id: string
  name: string
  category: string | null
  address: string | null
  locality: string | null
  postcode: string | null
  region: string | null
  country: string | null
  lat: number
  lng: number
  website: string | null
  domain: string | null
  phones: Contact[]
  emails: Contact[]
  socials: string[]
  confidence: number
  source: string
  crawl_status: 'ok' | 'blocked' | 'robots' | 'error' | (string & {}) | null
  icp_score: number | null
  icp_reasons: string[] | null
  icp_signals: IcpSignals | null
  outreach_angle: string | null
  outreach_opener: string | null
}

export interface LeadPage {
  total: number
  offset: number
  limit: number
  leads: Lead[]
}

export interface LeadFilters {
  has_email?: boolean
  has_phone?: boolean
  has_website?: boolean
  min_score?: number
  verified?: boolean
}

export interface StatusEvent {
  seq: number
  at: string
  message: string
}

interface ValidationItem {
  loc: (string | number)[]
  msg: string
  type: string
}

/** Any failed call. `status` 0 means the server could not be reached at all. */
export class ApiError extends Error {
  status: number
  /** Field name to message, for a 422 that names fields. */
  fields: Record<string, string>

  constructor(status: number, message: string, fields: Record<string, string> = {}) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.fields = fields
  }
}

export function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

export function normaliseBaseUrl(raw: string): string {
  return raw.trim().replace(/\/+$/, '')
}

async function toError(response: Response): Promise<ApiError> {
  let detail: unknown
  try {
    detail = (await response.json()).detail
  } catch {
    detail = undefined
  }
  if (Array.isArray(detail)) {
    const fields: Record<string, string> = {}
    const lines: string[] = []
    for (const item of detail as ValidationItem[]) {
      const field = item.loc.filter((part) => part !== 'body').join('.')
      const message = item.msg.replace(/^Value error, /, '')
      if (field) fields[field] = message
      lines.push(field ? `${field}: ${message}` : message)
    }
    return new ApiError(response.status, lines.join(' ') || 'The request was not valid.', fields)
  }
  if (typeof detail === 'string') return new ApiError(response.status, detail)
  return new ApiError(response.status, `The server answered ${response.status} ${response.statusText}`.trim())
}

function query(values: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams()
  for (const [name, value] of Object.entries(values)) {
    if (value !== undefined) search.set(name, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export function createApi(session: Session) {
  const base = normaliseBaseUrl(session.baseUrl)

  async function call(path: string, init: RequestInit = {}): Promise<Response> {
    let response: Response
    try {
      response = await fetch(`${base}${path}`, {
        ...init,
        headers: { ...init.headers, Authorization: `Bearer ${session.key}` },
      })
    } catch (error) {
      if (isAbort(error)) throw error
      throw new ApiError(0, `Could not reach the API at ${base}. Check the address and that the server is running.`)
    }
    if (!response.ok) throw await toError(response)
    return response
  }

  async function json<T>(path: string, init?: RequestInit): Promise<T> {
    return (await call(path, init)).json() as Promise<T>
  }

  return {
    baseUrl: base,

    me: (signal?: AbortSignal) => json<Me>('/me', { signal }),

    usage: (limit: number, signal?: AbortSignal) => json<Usage>(`/usage${query({ limit })}`, { signal }),

    searches: async (limit: number, signal?: AbortSignal) =>
      (await json<{ searches: Job[] }>(`/searches${query({ limit })}`, { signal })).searches,

    search: (id: string, signal?: AbortSignal) => json<Job>(`/searches/${encodeURIComponent(id)}`, { signal }),

    startSearch: (request: SearchRequest) =>
      json<Job>('/searches', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(request),
      }),

    leads: (id: string, filters: LeadFilters, offset: number, limit: number, signal?: AbortSignal) =>
      json<LeadPage>(`/searches/${encodeURIComponent(id)}/leads${query({ ...filters, offset, limit })}`, { signal }),

    /** Fetches the CSV with the key in the header and hands it to the browser as a download. */
    downloadCsv: async (id: string, filters: LeadFilters) => {
      const response = await call(`/searches/${encodeURIComponent(id)}/export.csv${query({ ...filters })}`)
      const link = document.createElement('a')
      link.href = URL.createObjectURL(await response.blob())
      link.download = `prospektor-${id}.csv`
      document.body.append(link)
      link.click()
      link.remove()
      setTimeout(() => URL.revokeObjectURL(link.href), 1000)
    },

    /**
     * Reads the event stream with fetch, because EventSource cannot send the key.
     * Resolves with the final job on `end`, or null when the stream dropped first:
     * call again with the last seq seen.
     */
    follow: async (id: string, after: number, onStatus: (event: StatusEvent) => void, signal: AbortSignal): Promise<Job | null> => {
      const response = await call(`/searches/${encodeURIComponent(id)}/events${query({ after })}`, { signal })
      if (!response.body) return null
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
      let buffer = ''
      for (;;) {
        const { value, done } = await reader.read()
        if (done) return null
        buffer += value.replace(/\r\n/g, '\n')
        const blocks = buffer.split('\n\n')
        buffer = blocks.pop() ?? ''
        for (const block of blocks) {
          const event = block.match(/^event: (.*)$/m)?.[1]
          const data = block.match(/^data: (.*)$/m)?.[1]
          if (!event || !data) continue // keep-alive comment
          if (event === 'status') onStatus(JSON.parse(data) as StatusEvent)
          if (event === 'end') return JSON.parse(data) as Job
        }
      }
    },
  }
}

export type Api = ReturnType<typeof createApi>

/** What one lead may cost in this search: the lead, plus scoring and verification when asked for. */
export function unitCost(costs: Costs, scoring: boolean, verifying: boolean): number {
  return costs.per_lead + (scoring ? costs.per_scored_lead : 0) + (verifying ? (costs.per_verified_email ?? 0) : 0)
}

/** The request that would run a past search again, as it ran. */
export function requestFrom(params: SearchParams, category = params.category): SearchRequest {
  const request: SearchRequest = {
    category,
    region: params.region,
    radius_km: params.radius_km,
    limit: params.limit,
    crawl: params.crawl,
    include_personal: params.include_personal,
    min_confidence: params.min_confidence,
  }
  if (params.icp) {
    request.icp = params.icp
    request.offer = params.offer
    request.tone = params.tone
    request.score_threshold = params.score_threshold
  }
  if (params.verify || params.only_verified) {
    request.verify = true
    request.only_verified = Boolean(params.only_verified)
  }
  return request
}

export function isActive(job: Pick<Job, 'status'>): boolean {
  return job.status === 'queued' || job.status === 'running'
}

/** Categories offered by a failed job's "Did you mean: a, b?" error. */
export function suggestionsIn(error: string | null): string[] {
  const match = error?.match(/Did you mean:?\s*(.+?)\??\s*$/i)
  if (!match) return []
  return match[1]
    .split(/,|\bor\b/)
    .map((name) => name.trim().replace(/^['"]|['"]$/g, ''))
    .filter(Boolean)
}
