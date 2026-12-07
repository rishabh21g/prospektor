/* The words a search is told in (screens.md §7): its sentence, its state word, the stage line
   and the narrator's sentence per stage. Wording is the design; logic stays out of components. */

import { count, distance, listWords, shortPlace, type DistanceUnit, pluralWords } from '@/lib/format'
import type { Search, SearchParams, SearchProgress, SearchRegion, SearchStatus } from '@/lib/types/api'

export type StepKey = 'find' | 'read' | 'check' | 'score' | 'done'
export interface Step {
  key: StepKey
  label: string
  state: 'done' | 'current' | 'upcoming'
}

const LABELS: Record<StepKey, string> = { find: 'Find', read: 'Read websites', check: 'Check emails', score: 'Score', done: 'Done' }

const STAGE_STEP: Record<string, StepKey> = {
  discovering: 'find',
  crawling: 'read',
  finding_emails: 'read',
  checking_emails: 'check',
  verifying: 'check',
  scoring: 'score',
  finishing: 'done',
  done: 'done',
}

/** The step a `progress.stage` belongs to; null for queued and for a stage this build does not know. */
export const stepOf = (stage: string): StepKey | null => STAGE_STEP[stage] ?? null

/** Only the stages this search will run. */
export function plannedSteps(params: SearchParams): StepKey[] {
  const steps: StepKey[] = ['find']
  if (params.crawl !== false) steps.push('read')
  if (params.verify || params.only_verified) steps.push('check')
  if (params.icp) steps.push('score')
  steps.push('done')
  return steps
}

export function stageLine(params: SearchParams, status: SearchStatus, current: StepKey | null): Step[] {
  const keys = plannedSteps(params)
  const finished = status === 'done' || status === 'partial'
  const stopped = status === 'failed' || status === 'cancelled'
  // A stage this search does not show (verifying with verification off) counts as the next shown one.
  const order: StepKey[] = ['find', 'read', 'check', 'score', 'done']
  const at = current === null ? -1 : keys.findIndex((key) => order.indexOf(key) >= order.indexOf(current))
  return keys.map((key, index) => {
    let state: Step['state'] = 'upcoming'
    if (finished || index < at) state = 'done'
    else if (index === at && !stopped) state = 'current'
    return { key, label: LABELS[key], state }
  })
}

export type StateWord = 'Searching' | 'Stopping' | 'Found' | 'Sent' | 'Stopped' | 'Needs attention'

export function stateWord(search: Pick<Search, 'status' | 'error_code'>, sent = false): StateWord {
  switch (search.status) {
    case 'queued':
    case 'running':
      return 'Searching'
    case 'cancelling':
      return 'Stopping'
    case 'done':
      return sent ? 'Sent' : 'Found'
    case 'cancelled':
      return 'Stopped'
    case 'partial':
      return search.error_code === 'cancelled' ? 'Stopped' : 'Needs attention'
    default:
      return 'Needs attention'
  }
}

export interface Told {
  /** The categories as plural words, lower case. */
  what: string
  /** "within 10 km of Sydney" or "in Greater Sydney". */
  where: string
  /** "near Sydney", for the result sentence. */
  near: string
}

export function whereWords(place: string, radiusKm: number | null, unit: DistanceUnit = 'km'): string {
  const name = shortPlace(place)
  return radiusKm === null ? `in ${name}` : `within ${distance(radiusKm, unit)} of ${name}`
}

/** How a search is spoken of. `labels` are the category labels once loaded; ids stand in until then. */
export function told(search: Pick<Search, 'params' | 'region'>, labels: string[], unit: DistanceUnit = 'km'): Told {
  const what = listWords(labels.map(pluralWords)) || 'businesses'
  const region: Pick<SearchRegion, 'name' | 'radius_km'> = search.region ?? { name: search.params.region, radius_km: search.params.radius_km ?? null }
  const place = /^-?\d/.test(region.name) ? 'the chosen point' : region.name
  return { what, where: whereWords(place, region.radius_km ?? null, unit), near: (region.radius_km ?? null) === null ? `in ${shortPlace(place)}` : `near ${shortPlace(place)}` }
}

/** "0:07", "1:42", "1:03:20": how long a search has been going. Never negative, whatever the clocks say. */
export function elapsedWords(sinceMs: number, nowMs: number): string {
  const seconds = Math.max(0, Math.floor((nowMs - sinceMs) / 1000))
  const pad = (value: number) => String(value).padStart(2, '0')
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return hours > 0 ? `${hours}:${pad(minutes)}:${pad(seconds % 60)}` : `${minutes}:${pad(seconds % 60)}`
}

const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1)

/** The header: "Dentists within 10 km of Sydney". */
export const searchSentence = (search: Pick<Search, 'name'>, words: Told) => search.name || capital(`${words.what} ${words.where}`)

const soFar = (done?: number | null, total?: number | null) => (typeof done === 'number' && total ? ` ${count(done)} of ${count(total)} so far.` : '')

/** The Done sentence: "We found 212 dentists near Sydney. 163 have an email, 209 a phone." */
export function foundSentence(words: Told, progress: Pick<SearchProgress, 'leads' | 'with_email' | 'with_phone'>): string {
  const found = progress.leads ?? 0
  if (found === 0) return `We do not know of any ${words.what} ${words.where}.`
  const have: string[] = []
  if (typeof progress.with_email === 'number') have.push(`${count(progress.with_email)} ${progress.with_email === 1 ? 'has' : 'have'} an email`)
  if (typeof progress.with_phone === 'number') have.push(`${count(progress.with_phone)} a phone`)
  return `We found ${count(found)} ${words.what} ${words.near}.${have.length ? ` ${capital(have.join(', '))}.` : ''}`
}

/** What is happening now, and why it is worth the wait. `fetching`: the area's data is being downloaded first. */
export function narrate(status: SearchStatus, progress: SearchProgress, words: Told, fetching = false): string {
  if (status === 'failed') return 'This search could not run. You were not charged.'
  if (status === 'cancelled') return 'This search was stopped and nothing was kept.'
  if (status === 'done' || status === 'partial') return foundSentence(words, progress)
  if (status === 'cancelling') return 'Stopping the search.'
  if (status === 'queued' || progress.stage === 'queued') return 'Your search is next in line.'
  switch (stepOf(progress.stage)) {
    case 'find':
      if (fetching) return "This is the first search here, so we are fetching the area's data. About a minute."
      return `Looking up all the ${words.what} we know of ${words.where}.`
    case 'read':
      return `Reading each business's own website for an email and phone.${soFar(progress.crawl_done, progress.crawl_total)}`
    case 'check':
      return 'Checking that each email can actually receive mail, so you do not send to dead addresses.'
    case 'score':
      return `Comparing each business with the customer you described.${soFar(progress.score_done, progress.score_total).replace(' so far', '')}`
    case 'done':
      return 'Putting the list together.'
    default:
      // A stage added after this build: the API's own sentence is better than a guess.
      return progress.message || 'Working on your search.'
  }
}

/** Why a search stopped short, from `error_code`, in plain words. */
export function partialReason(code: string | null): string | null {
  switch (code) {
    case null:
    case 'cancelled':
      return null
    case 'deadline':
      return 'This search ran out of time before it finished, so some businesses may be missing an email.'
    case 'stalled':
      return 'This search stopped making progress and was ended early. What it found is kept.'
    default:
      return 'This search ended early. What it found is kept.'
  }
}

/** "34 websites could not be read (blocked or offline), so those businesses may be missing an email." */
export function unreadWebsites(statuses: Record<string, number> | undefined): string | null {
  if (!statuses) return null
  const unread = (statuses.blocked ?? 0) + (statuses.robots ?? 0) + (statuses.error ?? 0)
  if (unread === 0) return null
  return `${count(unread)} ${unread === 1 ? 'website' : 'websites'} could not be read (blocked or offline), so ${unread === 1 ? 'that business' : 'those businesses'} may be missing an email.`
}
