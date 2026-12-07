/* What the search stream has said so far (api-v2.md §7). Pure, so reconnects and replays can be
   tested: a `status` event is applied once whatever the stream repeats, and a `progress` event
   is a snapshot that simply replaces the last one. */

import type { Search, SearchProgress, SearchProgressEvent, SearchStatus, SearchStatusEvent } from '@/lib/types/api'

const KEPT_EVENTS = 200

export interface LiveState {
  /** The highest `seq` applied; anything at or below it has been seen. */
  lastSeq: number
  events: SearchStatusEvent[]
  progress: SearchProgress | null
  credits: { reserved: number; claimed: number } | null
  /** The search as its `end` event (or a poll) reported it; set once it is over. */
  final: Search | null
}

export const EMPTY_LIVE: LiveState = { lastSeq: 0, events: [], progress: null, credits: null, final: null }

export type LiveAction =
  | { type: 'batch'; statuses: SearchStatusEvent[]; progress: SearchProgressEvent | null }
  | { type: 'end'; search: Search }
  | { type: 'snapshot'; search: Search }

export const TERMINAL: readonly SearchStatus[] = ['done', 'partial', 'failed', 'cancelled']
export const isTerminal = (status: SearchStatus) => TERMINAL.includes(status)

export function liveFromSearch(search: Search): LiveState {
  const { reserved, claimed } = search.credits
  return { ...EMPTY_LIVE, progress: search.progress, credits: { reserved, claimed }, final: isTerminal(search.status) ? search : null }
}

function withStatuses(state: LiveState, statuses: SearchStatusEvent[]): LiveState {
  let { lastSeq, events } = state
  for (const event of [...statuses].sort((a, b) => a.seq - b.seq)) {
    if (event.seq <= lastSeq) continue
    if (events === state.events) events = [...events]
    events.push(event)
    lastSeq = event.seq
  }
  if (events === state.events) return state
  return { ...state, lastSeq, events: events.slice(-KEPT_EVENTS) }
}

export function reduceLive(state: LiveState, action: LiveAction): LiveState {
  if (action.type === 'batch') {
    const next = withStatuses(state, action.statuses)
    // Once the search is over, a late snapshot must not move the numbers back.
    if (!action.progress || state.final) return next
    const { credits, ...progress } = action.progress
    return { ...next, progress, credits }
  }
  if (state.final && action.type === 'snapshot') return state
  const { search } = action
  const final = action.type === 'end' || isTerminal(search.status) ? search : null
  return { ...state, progress: search.progress, credits: { reserved: search.credits.reserved, claimed: search.credits.claimed }, final }
}

/** True between the start of a region's first download and the categories that follow it. */
export function fetchingArea(events: readonly SearchStatusEvent[]): boolean {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index]
    if (event.type === 'stage.started' && event.stage === 'download') return true
    if (event.type !== 'search.started' && event.type !== 'plan.region') return false
  }
  return false
}

/** Rows changed when the count of leads or of websites read did: the cue to re-read the table. */
export function rowsChanged(before: SearchProgress | null, after: SearchProgress | null): boolean {
  if (!after) return false
  return before?.leads !== after.leads || before?.crawl_done !== after.crawl_done
}
