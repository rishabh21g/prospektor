/* The API's shapes as the screens use them, derived from the generated contract
   (lib/types/openapi.d.ts, from docs/api/openapi.json by `bun run gen:api`).

   A type here is the generated schema, except where the schema is looser than the chapter
   (docs/07-api/api-v2.md): a status or a verdict typed `string`, an object typed as a free map,
   a bbox typed `number[]`. Those are narrowed below, and nothing else is hand-written.
   An optional key may be absent from a response: read it with `??`, never as if it were there. */

import type { components } from './openapi'

type Schemas = components['schemas']

/** Replaces the fields of T named in N with their narrowed types, keeping whether each is optional. */
type Narrow<T, N> = Omit<T, keyof N> & N

/** west, south, east, north */
export type Bbox = [number, number, number, number]

export type Role = Schemas['MembershipOf']['role']
export type User = Schemas['User']
export type OrgSettings = Schemas['OrgSettings']
export type Org = Schemas['Org']
export type Membership = Schemas['MembershipOf']
export type SessionInfo = Schemas['SessionInfo']

export type EmailMode = 'off' | 'log' | 'smtp'
export type SignupMode = 'open' | 'invite_only' | 'closed'
export type Meta = Narrow<Schemas['Meta'], { email_mode: EmailMode; signup_mode: SignupMode }>

export type Costs = Schemas['Costs']
export type Credits = Schemas['CreditBalance']

/** A job that reads a website and describes who it sells to (POST /ai/icp-from-site). */
export type IcpJob = Schemas['IcpJob']
export type IcpProfile = Schemas['IcpProfile']

/** `name` has a default on the server, so a request may leave it out. */
export type SignupRequest = Omit<Schemas['SignUpBody'], 'name'> & { name?: string }
export type LoginRequest = Schemas['LoginBody']
export type ResetPasswordRequest = Schemas['ResetBody']

/** The body of every non-2xx response (api-v2.md §2). */
export type ErrorEnvelope = Schemas['ErrorEnvelope']

export interface Page<T> {
  data: T[]
  /** Absent or null on the last page. */
  next_cursor?: string | null
  /** Present only when include_total=true was sent. */
  total?: number | null
}

export type Actor = Schemas['SearchActor']

export type SearchStatus = 'queued' | 'running' | 'cancelling' | 'done' | 'partial' | 'failed' | 'cancelled'

type SearchBody = Schemas['SearchParams']
type Defaulted = 'browser' | 'crawl' | 'find_emails' | 'min_confidence' | 'only_verified' | 'score_threshold' | 'tone' | 'verify'

/** The body of POST /searches and POST /searches/estimate; fields with a server default may be left out. */
export type SearchRequest = Omit<SearchBody, Defaulted> & Partial<Pick<SearchBody, Defaulted>>

/** `params` on a stored search: the request as the search ran it, without `budget`. */
export type SearchParams = Omit<SearchRequest, 'budget'>

export type SearchRegion = Narrow<Schemas['RegionOut'], { bbox: Bbox }>
export type SearchProgress = Schemas['Progress']
export type CreditLine = Schemas['CreditLine']
export type SearchCredits = Schemas['SearchCredits']
export type ProviderCalls = Schemas['ProviderCalls']

/** `summary` is a free map in the contract; these are the keys api-v2.md §7 names. Any may be absent. */
export interface SearchSummary {
  region?: string
  categories?: string[]
  found?: number
  after_dedupe?: number
  with_website?: number
  with_phone?: number
  with_email?: number
  phones_before_crawl?: number
  emails_before_crawl?: number
  crawl_statuses?: Record<string, number>
  scored?: number
  openers?: number
  ai_failed?: number
  ai_cost_usd?: number
  verified?: number
  verified_cached?: number
  verify_failed?: number
  by_source?: Record<string, number>
  emails_found?: number
  verify_skipped_budget?: number
  provider_usage?: ProviderCalls[]
}

export type Search = Narrow<
  Schemas['Search'],
  { status: SearchStatus; params: SearchParams; region?: SearchRegion | null; summary?: SearchSummary | null }
>

export type Estimate = Narrow<
  Schemas['Estimate'],
  {
    region: Narrow<Schemas['EstimateRegion'], { bbox: Bbox }>
    candidates?: Narrow<Schemas['Candidates'], { points: [number, number][] }> | null
  }
>

/** `data` of a `status` event on the search stream; `id:` is `seq`. */
export interface SearchStatusEvent {
  seq: number
  at: string
  /** Null for an event that belongs to no stage. */
  stage: string | null
  message: string
  type: string
  data: Record<string, unknown>
}

/** `data` of a `progress` event: the progress object plus the credits claimed so far. */
export type SearchProgressEvent = SearchProgress & { credits: { reserved: number; claimed: number } }

export type Verification = 'ok' | 'catch_all' | 'invalid' | 'disposable' | 'unknown'

export type Contact = Narrow<Schemas['Contact'], { verification?: Verification | null }>
export type LeadSource = Schemas['LeadSource']

export interface IcpSignals {
  services?: string[]
  online_booking?: boolean
  multi_location?: boolean
  size?: string | null
  other?: string[]
}

type LeadNarrowed = {
  phones: Contact[]
  emails: Contact[]
  crawl_status?: 'ok' | 'blocked' | 'robots' | 'error' | null
  icp_signals?: IcpSignals | null
}

export type Lead = Narrow<Schemas['Lead'], LeadNarrowed>
export type LeadActivity = Schemas['Activity']
export type LeadDetail = Narrow<Schemas['LeadDetail'], LeadNarrowed>

/** GET /searches/{id}/leads adds `complete`: false while rows may still appear and fill in. */
export type LeadsPage = Narrow<Schemas['LeadPage'], { data: Lead[] }>

export type LeadFilter = Schemas['LeadFilter']

export type LeadSortKey = 'score' | 'confidence' | 'name' | 'created_at'
export type LeadSort = LeadSortKey | `-${LeadSortKey}`

/** What POST /leads/bulk acts on: ids, or a filter minus the rows unticked. Never a bare search or list. */
export type LeadSelection = Schemas['LeadSelection']

/** What POST /exports takes: a lead selection, or a whole search or list by id. */
export type ExportSelection = Schemas['Selection']

export type BulkAction = Schemas['BulkAction']
export type BulkResult = Schemas['BulkResult']

export type Category = Schemas['Category']
export type CategoryMatch = Schemas['CategoryMatch']
export type CategoryNode = Schemas['CategoryNode']

export type RegionMatch = Narrow<Schemas['Place'], { bbox: Bbox }>

export type ExportFormat = Schemas['ExportCreate']['format']
export type ExportCreate = Schemas['ExportCreate']
export type ExportJob = Narrow<Schemas['Export'], { selection: ExportSelection }>

/* Platform administration (api-v2.md §21): present only for a platform admin. */
export type AdminUser = Schemas['AdminUser']
export type AdminOrg = Schemas['AdminOrg']
export type GrantRequest = Schemas['GrantBody']
export type ResetLink = Schemas['ResetLink']

/* A drafted email for one lead (api-v2.md, leads): it is shown to copy, never sent. */
export type DraftRequest = Schemas['DraftRequest']
export type EmailDraft = Schemas['EmailDraft']
