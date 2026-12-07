/* The arithmetic and wording of the usage screen (screens.md §14). Pure: no fetching, no clock
   except the one passed in. Days are UTC, as the usage counters are (credits.md §7). */

import type { Costs } from '@/lib/types/api'
import type { LedgerEntry, UsageRow } from '@/lib/types/settings'

export const USAGE_DAYS = 30

const DAY_MS = 864e5
const isoDay = (at: Date) => at.toISOString().slice(0, 10)

/** The last `days` UTC days, today included, as the `from` and `to` of GET /usage. */
export function dayWindow(now: Date, days = USAGE_DAYS): { from: string; to: string } {
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  return { from: isoDay(new Date(today - (days - 1) * DAY_MS)), to: isoDay(new Date(today)) }
}

export interface DayValue {
  /** `YYYY-MM-DD` */
  day: string
  value: number
}

/** One value per day from `from` to `to`: the API leaves out days with nothing, a chart must not. */
export function dailySeries(rows: UsageRow[], from: string, to: string, metric = 'credits_spent'): DayValue[] {
  const byDay = new Map<string, number>()
  for (const row of rows) if (row.metric === metric && row.day) byDay.set(row.day, (byDay.get(row.day) ?? 0) + row.value)
  const out: DayValue[] = []
  const last = Date.parse(`${to}T00:00:00Z`)
  for (let at = Date.parse(`${from}T00:00:00Z`); at <= last && out.length <= 400; at += DAY_MS) {
    const day = isoDay(new Date(at))
    out.push({ day, value: byDay.get(day) ?? 0 })
  }
  return out
}

const SHORT_DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', timeZone: 'UTC' })

/** "7 Oct", for an axis tick. */
export const shortDay = (day: string) => SHORT_DAY.format(new Date(`${day}T00:00:00Z`))

export const sumOf = (rows: UsageRow[], metric: string) => rows.reduce((sum, row) => (row.metric === metric ? sum + row.value : sum), 0)

export interface BreakdownLine {
  key: string
  label: string
  units: number
  unitCost: number
  credits: number
}

/** The counters that are charged per unit, with the cost each one is charged at. */
const CHARGED: { metric: string; label: string; cost: (costs: Costs) => number }[] = [
  { metric: 'leads', label: 'Businesses found', cost: (costs) => costs.per_lead },
  { metric: 'scored_leads', label: 'Businesses scored', cost: (costs) => costs.per_scored_lead },
  { metric: 'verified_emails', label: 'Emails verified', cost: (costs) => costs.per_verified_email },
  { metric: 'found_emails', label: 'Emails found', cost: (costs) => costs.per_found_email },
  { metric: 'enrich_calls', label: 'Single lookups', cost: (costs) => costs.per_enrich },
]

export const USAGE_METRICS = ['credits_spent', ...CHARGED.map((line) => line.metric)].join(',')

export interface Breakdown {
  /** What was actually charged in the window (the `credits_spent` counter). */
  spent: number
  /** Units counted in the window at today's costs; lines with no units are left out. */
  lines: BreakdownLine[]
  /** Spent credits the lines do not account for: paid provider calls, or costs that have changed. */
  other: number
}

/**
 * What the credits went on. The API has no per-metric credit counter, so each line is the units
 * it counted multiplied by today's cost, and anything spent beyond those lines is "other".
 */
export function breakdown(rows: UsageRow[], costs: Costs): Breakdown {
  const spent = sumOf(rows, 'credits_spent')
  const lines = CHARGED.map(({ metric, label, cost }) => {
    const units = sumOf(rows, metric)
    return { key: metric, label, units, unitCost: cost(costs), credits: units * cost(costs) }
  }).filter((line) => line.units > 0)
  const accounted = lines.reduce((sum, line) => sum + line.credits, 0)
  return { spent, lines, other: Math.max(0, spent - accounted) }
}

const KIND_WORDS: Record<string, string> = {
  grant: 'Credits added',
  reserve: 'Held for a search',
  release: 'Returned from a search',
  settle: 'Search',
  charge: 'Single lookup',
  refund: 'Refund',
  adjust: 'Correction',
}

export const LEDGER_KINDS = Object.keys(KIND_WORDS)

export const kindWords = (kind: string) => KIND_WORDS[kind] ?? kind.replace(/_/g, ' ')

const METRIC_WORDS: Record<string, string> = {
  lead: 'businesses',
  scored_lead: 'businesses scored',
  verified_email: 'emails verified',
  found_email: 'emails found',
  enrich: 'lookups',
  paid_call: 'paid calls',
}

/** What a ledger entry was for, in words: "Starting credits", "Search, 50 businesses". */
export function ledgerWhat(entry: Pick<LedgerEntry, 'kind' | 'reason' | 'metric' | 'units' | 'source'>): string {
  if (entry.kind === 'grant' && entry.reason === 'signup') return 'Starting credits'
  const base = kindWords(entry.kind)
  if ((entry.kind === 'settle' || entry.kind === 'charge') && entry.metric && typeof entry.units === 'number') {
    const what = METRIC_WORDS[entry.metric] ?? entry.metric.replace(/_/g, ' ')
    return `${base}, ${new Intl.NumberFormat('en').format(entry.units)} ${what}${entry.source ? ` (${entry.source.replace(/_/g, ' ')})` : ''}`
  }
  if ((entry.kind === 'grant' || entry.kind === 'refund' || entry.kind === 'adjust') && entry.reason) return `${base}: ${entry.reason}`
  return base
}

/** "+500", "−50": signed, with a real minus sign. */
export function signed(delta: number): string {
  const size = new Intl.NumberFormat('en').format(Math.abs(delta))
  return delta > 0 ? `+${size}` : delta < 0 ? `−${size}` : size
}

/** Who wrote an entry. A person is named from the member list when it is known. */
export function actorWords(actor: LedgerEntry['actor'], names: ReadonlyMap<string, string>): string {
  if (actor.type === 'user') return (actor.id && names.get(actor.id)) || 'A former member'
  if (actor.type === 'api_key') return 'An API key'
  return 'Prospektor'
}

const cell = (value: string) => `"${(/^[=+\-@]/.test(value) ? `'${value}` : value).replace(/"/g, '""')}"`

/** The ledger as CSV text. Cells that a spreadsheet would run as a formula are quoted as text. */
export function ledgerCsv(entries: LedgerEntry[], names: ReadonlyMap<string, string>): string {
  const rows = entries.map((entry) =>
    // The amount is a number and stays one; only text cells need the formula guard.
    [...[entry.created_at, ledgerWhat(entry), entry.kind, entry.search_id ?? '', actorWords(entry.actor, names)].map(cell), String(entry.delta)].join(','),
  )
  return ['date,what,kind,search_id,by,credits', ...rows].join('\r\n') + '\r\n'
}
