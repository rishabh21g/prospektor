/* The cost sentence under the new-search form (screens.md §6.5). Costs are shown before they
   are incurred, and never from a number hardcoded here: they come from the estimate. */

import { businesses, count, credits, listWords } from '@/lib/format'
import type { Estimate } from '@/lib/types/api'

export interface CostInput {
  /** The categories as plural words, lower case: "dentists", "dentists and orthodontists". */
  what: string
  /** "within 10 km of Sydney" or "in Greater Sydney". */
  where: string
  /** Null is "All in the area". */
  limit: number | null
  estimate: Estimate | null
  /** The estimate call failed; the limit is still a hard cap. */
  failed: boolean
  /** From GET /credits, used when there is no estimate to read it from. */
  balance: number | null
  /** Credits per business, from `costs` in GET /credits; only used when the estimate failed. */
  unitCost: number | null
}

export interface CostLine {
  kind: 'incomplete' | 'ready' | 'none_found' | 'too_costly' | 'no_credits' | 'unknown'
  /** One plain sentence each. */
  lines: string[]
  /** The most credits the search can use, when known. */
  max: number | null
  /** The one-tap fix: search for as many as the balance pays for. */
  fitLimit: number | null
  canSubmit: boolean
}

const INCOMPLETE: CostLine = { kind: 'incomplete', lines: [], max: null, fitLimit: null, canSubmit: false }

export function costLine(input: CostInput): CostLine {
  const { what, where, limit, estimate, failed } = input
  if (!what || !where) return INCOMPLETE

  if (!estimate) {
    if (!failed) return INCOMPLETE
    const cap = limit !== null && input.unitCost !== null ? limit * input.unitCost : null
    const most = cap !== null ? `at most ${credits(cap)}` : input.balance !== null ? `no more than your ${credits(input.balance)}` : 'no more than your balance'
    return { kind: 'unknown', lines: [`We could not estimate this search. It will use ${most}.`], max: cap, fitLimit: null, canSubmit: true }
  }

  const { balance, cost, candidates } = estimate
  // Absent when the API could not work out what the balance pays for.
  const affordable = estimate.affordable_leads ?? 0
  const found = candidates?.total ?? null
  if (found === 0) {
    return { kind: 'none_found', lines: [`We do not know of any ${what} ${where}.`], max: 0, fitLimit: null, canSubmit: false }
  }

  const wanted = found === null ? limit : limit === null ? found : Math.min(limit, found)
  const max = cost.max ?? (wanted === null ? null : wanted * cost.unit)
  const opening = found === null ? `Up to ${limit === null ? 'every one of the' : count(limit)} ${what} ${where}.` : `About ${count(found)} ${what} ${where}.`

  // Too little for even one business: the API answers 402, whether or not a ceiling is known.
  const broke = balance < cost.unit
  if (broke || (max !== null && max > balance)) {
    if (broke || balance <= 0 || affordable <= 0) {
      return { kind: 'no_credits', lines: [opening, `You have ${balance <= 0 ? 'no credits' : credits(balance)} left, which is not enough for this search.`], max, fitLimit: null, canSubmit: false }
    }
    return {
      kind: 'too_costly',
      lines: [opening, `You have ${credits(balance)}. Search for up to ${count(affordable)} instead?`],
      max,
      fitLimit: affordable,
      canSubmit: false,
    }
  }

  const perBusiness = cost.breakdown.find((line) => line.metric === 'lead')?.unit_cost ?? cost.unit
  const forList = wanted === null ? null : wanted * perBusiness
  const extras = max !== null && forList !== null ? max - forList : 0
  const asked = limit !== null && found !== null && limit < found ? `You asked for up to ${count(limit)}, so this` : 'This'
  let spend: string
  if (max === null) spend = `${asked} uses no more than your ${credits(balance)}.`
  else if (extras > 0 && forList !== null) spend = `${asked} uses at most ${count(forList)} for the list, plus up to ${count(extras)} for ${extrasWords(cost.breakdown)}, of your ${credits(balance)}.`
  else spend = `${asked} uses at most ${count(max)} of your ${credits(balance)}.`
  return { kind: 'ready', lines: [opening, spend], max, fitLimit: null, canSubmit: true }
}

/** What the credits beyond the list pay for, from the estimate's cost lines. */
function extrasWords(breakdown: { metric: string }[]): string {
  const words: Record<string, string> = { scored_lead: 'scoring', verified_email: 'email checks', found_email: 'finding emails' }
  const named = breakdown.map((line) => words[line.metric]).filter(Boolean)
  return named.length ? listWords(named) : 'email checks'
}

/** The line shown when the API refuses a search for lack of credits (402), from its details `{balance, needed}`. */
export function insufficientLine(details: Record<string, unknown>): string {
  const balance = typeof details.balance === 'number' ? details.balance : null
  const needed = typeof details.needed === 'number' ? details.needed : null
  if (balance === null || needed === null) return 'You do not have enough credits for this search.'
  // `needed` is what one business costs in this search: the API refuses only when the balance cannot pay for one.
  return `Each business in this search costs ${credits(needed)} and you have ${balance <= 0 ? 'none' : count(balance)}.`
}

/** "163 downloaded" style counts for the done state. */
export const downloaded = (rows: number) => `${businesses(rows)} downloaded.`
