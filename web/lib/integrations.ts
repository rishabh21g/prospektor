/* Rules and wording shared by the integrations screens (screens.md §8.5 and §11). Pure.
   A "sync run" is "a send" to the person reading. */

import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { businesses, count } from '@/lib/format'
import { canonicalJson } from '@/lib/idempotency'
import type {
  Connection,
  ConnectionStatus,
  ContactPolicy,
  ItemStatus,
  Mapping,
  ObjectKind,
  PreviewRecord,
  PushPreview,
  RunStatus,
  SkippedCount,
  SyncItem,
  SyncRun,
  WritePolicy,
} from '@/lib/types/integrations'

const TOOLS: Record<string, string> = { hubspot: 'HubSpot', clay: 'Clay', apollo: 'Apollo', prospeo: 'Prospeo', webhook: 'Webhook' }

/** The tool's name as people write it; a send whose connection is gone has no provider. */
export const toolName = (provider: string | null | undefined) => (provider ? (TOOLS[provider] ?? provider.charAt(0).toUpperCase() + provider.slice(1)) : 'the tool')

const plural = (value: number, one: string, many: string) => `${count(value)} ${value === 1 ? one : many}`

/* Connections */

export const DEFAULT_CONTACT_POLICY: ContactPolicy = 'role_contact'

export const CONTACT_POLICIES: { value: ContactPolicy; label: string; description: string }[] = [
  { value: 'role_contact', label: 'One contact for each business', description: 'The company, plus one contact for its best email address.' },
  { value: 'all_emails', label: 'A contact for each email', description: 'The company, plus a contact for every email address found.' },
  { value: 'company_only', label: 'Companies only', description: 'No contacts. Email addresses are kept on the company.' },
]

/* A tool that takes rows (Clay) has no contacts to make: its two choices, in its own words (clay.md §2.2). */
const ROW_POLICIES: typeof CONTACT_POLICIES = [
  { value: 'company_only', label: 'One row for each business', description: 'Every email address of the business is on its row.' },
  { value: 'row_per_email', label: 'One row for each email', description: 'A business with three email addresses becomes three rows. Each one uses a submission.' },
]

/** Whether this connection was made by pasting a webhook URL: the tool takes rows, and reconnecting is pasting a new URL. */
export const pastesUrl = (source: { auth_kind: string } | { auth_kinds: string[] }) =>
  'auth_kind' in source ? source.auth_kind === 'webhook_url' : source.auth_kinds.includes('webhook_url')

/** The "What gets sent" choices of a connection, and the one it has. */
export function contactPolicies(connection: Pick<Connection, 'settings' | 'auth_kind'>): { options: typeof CONTACT_POLICIES; value: ContactPolicy } {
  if (!pastesUrl(connection)) return { options: CONTACT_POLICIES.filter((policy) => policy.value !== 'row_per_email'), value: contactPolicyOf(connection) }
  return { options: ROW_POLICIES, value: connection.settings.contact_policy === 'row_per_email' ? 'row_per_email' : 'company_only' }
}

export const WEBHOOK_WARN_AT = 0.8

/** How much of a webhook's submission cap Prospektor has used (clay.md §2.4). Null for a tool with no cap, or with it switched off. */
export function webhookUse(connection: Pick<Connection, 'settings'>): { used: number; cap: number; left: number; warn: boolean; full: boolean } | null {
  const { submissions_used: used, submission_cap: cap, auto_delete: unlimited } = connection.settings
  if (typeof cap !== 'number' || cap <= 0 || unlimited === true) return null
  const sent = typeof used === 'number' ? used : 0
  return { used: sent, cap, left: Math.max(cap - sent, 0), warn: sent >= cap * WEBHOOK_WARN_AT, full: sent >= cap }
}

/** "1,204 of 50,000 rows used." and, near the cap, what to do about it. */
export function webhookUseWords(use: NonNullable<ReturnType<typeof webhookUse>>, provider: string): string {
  const tool = toolName(provider)
  const line = `${count(use.used)} of ${count(use.cap)} rows used on this webhook.`
  if (use.full) return `${line} ${tool} takes no more on it: make a new webhook in ${tool} and paste its URL here.`
  if (use.warn) return `${line} ${count(use.left)} left. ${tool} keeps this count even when rows are deleted, so plan a new webhook.`
  return line
}

/** Why pasting a key or a URL did not connect the tool. The API's sentence about the value is shown as it is. */
export function connectProblemWords(error: unknown, provider: string): string {
  if (!(error instanceof ApiError)) return UNREACHABLE_MESSAGE
  const tool = toolName(provider)
  if (error.code === 'conflict') return provider === 'webhook' ? 'That webhook is already connected here.' : `That ${tool} webhook is already connected here.`
  if (error.code === 'validation_failed') return error.fields.secret ?? Object.values(error.fields)[0] ?? `${tool} did not accept that.`
  return error.message
}

export const contactPolicyOf = (connection: Pick<Connection, 'settings'>): ContactPolicy => {
  const stored = connection.settings.contact_policy
  return stored === 'row_per_email' || CONTACT_POLICIES.some((policy) => policy.value === stored) ? (stored as ContactPolicy) : DEFAULT_CONTACT_POLICY
}

const CONNECTION_STATUS: Record<ConnectionStatus, string> = {
  active: 'Connected',
  needs_reauth: 'Needs reconnecting',
  disconnected: 'Disconnected',
}

export const connectionStatusWords = (status: ConnectionStatus) => CONNECTION_STATUS[status] ?? status

/** "Acme CRM" where the tool told us the account's name, else the label. */
export const accountName = (connection: Pick<Connection, 'external_account_name' | 'label'>) => connection.external_account_name || connection.label

/** The line under a connection that cannot send, or null when it can. */
export function connectionProblem(connection: Pick<Connection, 'status' | 'provider' | 'last_error_code'> & { auth_kind?: string }): string | null {
  if (connection.status !== 'needs_reauth') return null
  const tool = toolName(connection.provider)
  if (connection.auth_kind === 'webhook_url') return `${connection.provider === 'webhook' ? 'The receiving service' : tool} stopped accepting this webhook URL or its token. Paste a new one to carry on sending. Nothing is sent until then.`
  if (connection.last_error_code === 'missing_scope') return `${tool} did not give Prospektor everything it asks for. Reconnect and accept every permission. Nothing is sent until then.`
  return `${tool} stopped accepting this connection. Reconnect to carry on sending. Nothing is sent until then.`
}

/** Why connecting did not work, from `?error=` on the callback route. */
export function callbackErrorWords(error: string, provider: string): string {
  const tool = toolName(provider)
  switch (error) {
    case 'access_denied':
    case 'cancelled':
      return `${tool} was not connected. Nothing was changed.`
    case 'auth_expired':
      return `${tool} did not accept the sign-in. Nothing was changed.`
    case 'different_account':
      return `You signed in to a different ${tool} account. The connection you were reconnecting was not changed; the other account now has a connection of its own.`
    case 'missing_scope':
      return `${tool} did not give Prospektor everything it asks for. Accept every permission to connect.`
    case 'rate_limited':
      return `${tool} is limiting requests at the moment. Wait a minute before connecting.`
    case 'network':
      return `Prospektor could not reach ${tool}.`
    default:
      return `${tool} could not be connected.`
  }
}

/* Sends */

const RUN_STATUS: Record<RunStatus, string> = {
  queued: 'Waiting',
  running: 'Sending',
  paused: 'Paused',
  succeeded: 'Sent',
  partial: 'Sent, some need attention',
  failed: 'Failed',
  cancelled: 'Cancelled',
}

export const runStatusWords = (status: RunStatus) => RUN_STATUS[status] ?? status

export const isRunActive = (status: RunStatus) => status === 'queued' || status === 'running'
export const isRunEnded = (status: RunStatus) => status === 'succeeded' || status === 'partial' || status === 'failed' || status === 'cancelled'

export const RUN_POLL_MS = 2000
const PAUSED_POLL_MS = 15_000

/** How often to re-read a send: every 2 seconds while it works, slowly while it waits, never once it ended. */
export const runPollMs = (status: RunStatus | undefined): number | false =>
  status === undefined ? false : isRunActive(status) ? RUN_POLL_MS : status === 'paused' ? PAUSED_POLL_MS : false

/** Percent of batches sent; undefined until the send has been split into batches. */
export function runFraction(run: Pick<SyncRun, 'batches_done' | 'batches_total'>): number | undefined {
  if (!run.batches_total || run.batches_total <= 0) return undefined
  return Math.max(0, Math.min(100, Math.round((run.batches_done / run.batches_total) * 100)))
}

type Counts = Pick<SyncRun, 'created_count' | 'updated_count' | 'unchanged_count' | 'skipped_count' | 'failed_count'>

/** Records left out for any reason: unchanged ones are a kind of skipped, counted apart by the API. */
export const leftOut = (run: Counts) => run.unchanged_count + run.skipped_count

export const needsAttention = (run: Pick<SyncRun, 'failed_count'>) => run.failed_count

/** "161 created, 4 updated, 3 left out, 2 failed". Zero parts are dropped, except "created". */
export function runCountsWords(run: Counts): string {
  const parts = [`${count(run.created_count)} created`]
  if (run.updated_count > 0) parts.push(`${count(run.updated_count)} updated`)
  if (leftOut(run) > 0) parts.push(`${count(leftOut(run))} left out`)
  if (run.failed_count > 0) parts.push(`${count(run.failed_count)} failed`)
  return parts.join(', ')
}

/** Why a send is waiting, and what ends the wait. */
export function runPausedWords(run: Pick<SyncRun, 'error_code' | 'provider'> & { error_message?: string | null }): string {
  const tool = toolName(run.provider)
  if (run.error_code === 'quota_exhausted' && run.provider === 'clay')
    return `This ${tool} webhook has taken every row it accepts. Make a new webhook in ${tool} and paste its URL under Integrations: the send carries on from where it stopped.`
  // The API says when the tool's window reopens, where it knows ("It carries on at 14:00 UTC on 8 October.").
  const when = run.error_code === 'quota_exhausted' ? /It carries on at ([^.]+)\./.exec(run.error_message ?? '')?.[1] : undefined
  if (when) return `${tool} has reached its limit for now. The send carries on by itself at ${when}.`
  if (run.error_code === 'quota_exhausted') return `${tool} has reached its limit for now. The send carries on by itself when the limit resets.`
  return `${tool} needs reconnecting. The send carries on from where it stopped once it is reconnected.`
}

/** The sentence at the top of a send. */
export function runSentence(run: SyncRun): string {
  const tool = toolName(run.provider)
  switch (run.status) {
    case 'queued':
      return `Waiting to send to ${tool}.`
    case 'running':
      return run.total_items > 0 ? `Sending ${plural(run.total_items, 'record', 'records')} to ${tool}.` : `Getting the records ready for ${tool}.`
    case 'paused':
      return runPausedWords(run)
    case 'succeeded':
      return `Sent to ${tool}: ${runCountsWords(run)}.`
    case 'partial':
      return `Sent to ${tool}, and ${plural(run.failed_count, 'record needs', 'records need')} attention: ${runCountsWords(run)}.`
    case 'failed':
      return `The send to ${tool} failed. ${runFailureWords(run)}`
    case 'cancelled':
      return `Cancelled. What was already sent stays in ${tool}: ${runCountsWords(run)}.`
    default:
      return runStatusWords(run.status)
  }
}

export function runFailureWords(run: Pick<SyncRun, 'error_code' | 'error_message' | 'provider'>): string {
  const tool = toolName(run.provider)
  switch (run.error_code) {
    case 'auth_expired':
    case 'missing_scope':
      return `${tool} needs reconnecting.`
    case 'not_found':
      return 'The connection it used is gone.'
    case 'quota_exhausted':
      return `${tool} has reached its limit.`
    case 'network':
      return `Prospektor could not reach ${tool}.`
    default:
      return run.error_message || `${tool} refused it.`
  }
}

const ITEM_STATUS: Record<ItemStatus, string> = {
  pending: 'Waiting',
  sending: 'Sending',
  created: 'Created',
  updated: 'Updated',
  unchanged: 'No change',
  skipped: 'Left out',
  failed: 'Failed',
  unknown: 'Not confirmed',
}

export const itemStatusWords = (status: ItemStatus) => ITEM_STATUS[status] ?? status

const KIND_ONE: Record<string, string> = { company: 'Company', contact: 'Contact', row: 'Row' }
const KIND_MANY: Record<string, string> = { company: 'Companies', contact: 'Contacts', row: 'Rows' }

export const kindWord = (kind: string) => KIND_ONE[kind] ?? kind
export const kindWords = (kind: string) => KIND_MANY[kind] ?? kind

const SKIP_REASON: Record<string, (tool: string) => string> = {
  suppressed: () => 'On your suppression list.',
  unchanged: (tool) => `Nothing has changed since it was last sent to ${tool}.`,
  already_sent: (tool) => `Already sent to ${tool}. Sending it again would add a second row.`,
  deleted_in_target: (tool) => `Deleted in ${tool}, so it is not created again.`,
  // A tool that only creates (Apollo): the record was there already and was left as it is.
  matched_existing: (tool) => `Already in ${tool}. It was not changed.`,
  not_found: () => 'The business is no longer in Prospektor.',
}

/** Why one record was left out or failed, in a sentence. Empty when there is nothing to say. */
export function itemReasonWords(item: Pick<SyncItem, 'status' | 'error_code' | 'error_message'>, provider: string): string {
  const tool = toolName(provider)
  if (item.status === 'skipped' || item.status === 'unchanged') {
    return SKIP_REASON[item.error_code ?? (item.status === 'unchanged' ? 'unchanged' : '')]?.(tool) ?? item.error_message ?? ''
  }
  // A webhook only appends: a second send of a row that did arrive is a second row.
  if (item.status === 'unknown' && provider === 'clay') return `${tool} did not say whether this arrived. Look for it in your table before sending it again, or it may be there twice.`
  // Apollo matches a business with no website on nothing, so a second send could be a second account.
  if (item.status === 'unknown' && provider === 'apollo') return `${tool} did not say whether this arrived. Look for it in ${tool} before sending it again, or it may be there twice.`
  if (item.status === 'unknown') return `${tool} did not say whether this arrived. Sending it again is safe.`
  if (item.status !== 'failed') return ''
  switch (item.error_code) {
    case 'invalid_value':
      return `${tool} rejected one of the values.`
    case 'missing_required':
      return item.error_message || `${tool} needs something this record does not have.`
    case 'rate_limited':
      return `${tool} was limiting requests. Send it again.`
    case 'auth_expired':
    case 'missing_scope':
      return `${tool} needs reconnecting.`
    case 'quota_exhausted':
      return `${tool} had reached its limit.`
    case 'network':
      return `Prospektor could not reach ${tool}. Send it again.`
    case 'not_found':
      return `${tool} no longer has this record.`
    default:
      return `${tool} refused this record.`
  }
}

/** The filter above the records of a send. */
export const ITEM_FILTERS = [
  { value: 'all', label: 'All records' },
  { value: 'failed,unknown', label: 'Need attention' },
  { value: 'created', label: 'Created' },
  { value: 'updated', label: 'Updated' },
  { value: 'skipped,unchanged', label: 'Left out' },
  { value: 'pending,sending', label: 'Still to send' },
]

/** Records that failed come first when there are any: that is what the person came to see. */
export const defaultItemFilter = (run: Pick<SyncRun, 'failed_count'>) => (run.failed_count > 0 ? 'failed,unknown' : 'all')

/** What `status=` takes for a filter; nothing for "all". */
export const itemStatusParam = (filter: string) => (filter === 'all' ? '' : filter)

/* The send dialog */

/** One line per reason records are left out of a send. `suppressed` counts businesses; the others count records. */
export function skipWords({ reason, count: many }: SkippedCount, provider: string): string {
  const tool = toolName(provider)
  switch (reason) {
    case 'suppressed':
      return `${plural(many, 'business is', 'businesses are')} on your suppression list.`
    case 'unchanged':
      return `${plural(many, 'record has', 'records have')} not changed since the last send to ${tool}.`
    case 'already_sent':
      return `${plural(many, 'row was', 'rows were')} sent to ${tool} before and will not be sent twice.`
    case 'deleted_in_target':
      return `${plural(many, 'record was', 'records were')} deleted in ${tool} and will not be created again.`
    case 'not_found':
      return `${plural(many, 'business is', 'businesses are')} no longer in Prospektor.`
    default:
      return `${plural(many, 'record', 'records')} left out (${reason.replace(/_/g, ' ')}).`
  }
}

export const skippedTotal = (preview: Pick<PushPreview, 'skipped'>) => preview.skipped.reduce((sum, entry) => sum + entry.count, 0)

/** "212 businesses: 380 records will be sent to HubSpot, 5 left out." A record is a company or a contact. */
export function previewSentence(preview: Pick<PushPreview, 'total' | 'will_send' | 'skipped'>, provider: string): string {
  const tool = toolName(provider)
  const out = skippedTotal(preview)
  if (preview.total === 0) return 'There are no businesses here to send.'
  if (preview.will_send === 0) return `Nothing would be sent to ${tool}: all ${businesses(preview.total)} are left out.`
  return `${businesses(preview.total)}: ${plural(preview.will_send, 'record', 'records')} will be sent to ${tool}${out > 0 ? `, ${count(out)} left out` : ''}.`
}

const shown = (value: unknown): string => (value === null || value === undefined ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value))

/** The first few values of an example record, as text. */
export function previewFields(record: Pick<PreviewRecord, 'payload'>, limit = 6): { field: string; value: string }[] {
  return Object.entries(record.payload)
    .map(([field, value]) => ({ field, value: shown(value) }))
    .filter((entry) => entry.value !== '')
    .slice(0, limit)
}

/** Why a send could not be started. */
export function sendProblemWords(error: unknown, provider: string): string {
  if (!(error instanceof ApiError)) return UNREACHABLE_MESSAGE
  const tool = toolName(provider)
  if (error.code === 'email_not_verified') return 'Confirm your email before sending. The link is in your inbox.'
  if (error.code === 'search_not_ready') return 'This search is still running. Send the list once it has finished.'
  // A capped webhook that cannot take the whole send: the API's sentence carries the numbers (clay.md §2.4).
  if (error.code === 'conflict' && typeof error.details.remaining === 'number') return error.message
  if (error.code === 'conflict') return `${tool} needs reconnecting before anything can be sent.`
  if (error.status === 429) return 'Too many sends at once. Try again shortly.'
  return error.message
}

const RUN_STATUSES = new Set<string>(Object.keys(RUN_STATUS))

/** A refused "Send the failed ones again" or "Cancel", in the person's words. */
export function runActionProblemWords(action: 'retry' | 'cancel', error: unknown, provider: string): string {
  if (!(error instanceof ApiError)) return UNREACHABLE_MESSAGE
  if (error.code !== 'conflict') return error.message
  if (action === 'cancel') return 'This send has already finished.'
  const status = error.details.status
  if (typeof status === 'string' && !RUN_STATUSES.has(status)) return `${toolName(provider)} needs reconnecting first.`
  if (typeof status === 'string') return 'This send has not finished yet.'
  return 'There is nothing to send again.'
}

/* Field mapping */

const KEY_SOURCES = new Set(['prospektor_id', 'email'])

/** The rows a tool matches records on (framework §7.3): they are always sent. */
export const isKeyRow = (mapping: Pick<Mapping, 'source_field' | 'target_field'>) =>
  Boolean(mapping.source_field) && KEY_SOURCES.has(mapping.source_field as string) && mapping.target_field === mapping.source_field

export const KEY_ROW_REASON = 'This is how records are matched, so it is always sent.'

const WRITE_POLICY: Record<WritePolicy, string> = {
  always: 'Sent every time',
  first_push_only: 'Sent only the first time, so edits in the tool are kept',
}

export const writePolicyWords = (policy: WritePolicy, provider?: string) =>
  policy === 'first_push_only' && provider ? `Sent only the first time, so edits in ${toolName(provider)} are kept` : WRITE_POLICY[policy]

const KIND_ORDER: ObjectKind[] = ['company', 'contact', 'row']

/** The rows of each kind of record, in the order they are stored. Kinds with no rows are left out. */
export function groupMappings(mappings: Mapping[]): { kind: ObjectKind; rows: Mapping[] }[] {
  return KIND_ORDER.map((kind) => ({ kind, rows: mappings.filter((mapping) => mapping.object_kind === kind).sort((a, b) => a.position - b.position) })).filter(
    (group) => group.rows.length > 0,
  )
}

export const mappingKey = (mapping: Pick<Mapping, 'object_kind' | 'target_field'>) => `${mapping.object_kind}:${mapping.target_field}`

/** What the API would refuse, said before it is asked. Null when the set can be saved. */
export function mappingProblem(mappings: Mapping[], sourceNames: string[]): string | null {
  const known = new Set(sourceNames)
  const seen = new Set<string>()
  for (const mapping of mappings) {
    const name = mapping.target_label || mapping.target_field
    if (mapping.source_field && !known.has(mapping.source_field)) return `${name}: choose a Prospektor field.`
    if (seen.has(mappingKey(mapping))) return `${name} is filled twice for a ${kindWord(mapping.object_kind).toLowerCase()}.`
    seen.add(mappingKey(mapping))
    if (isKeyRow(mapping) && !mapping.enabled) return `${name} is how records are matched; it cannot be switched off.`
  }
  return null
}

export const sameMappings = (a: Mapping[], b: Mapping[]) => canonicalJson(a) === canonicalJson(b)

/** One row changed, the rest as they were. */
export const withMapping = (mappings: Mapping[], key: string, change: Partial<Mapping>): Mapping[] =>
  mappings.map((mapping) => (mappingKey(mapping) === key ? { ...mapping, ...change } : mapping))

/** The send dialog's line for a connected tool; the account is named when there are several. */
export function sendLabel(connection: Pick<Connection, 'provider' | 'settings' | 'external_account_name' | 'label'> & { auth_kind?: string }, several = false): string {
  const what = connection.auth_kind === 'webhook_url' ? 'rows' : contactPolicyOf(connection) === 'company_only' ? 'companies' : 'companies and contacts'
  return `Send to ${toolName(connection.provider)}${several ? ` (${accountName(connection)})` : ''} as ${what}`
}
