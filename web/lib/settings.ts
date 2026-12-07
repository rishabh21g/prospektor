/* Rules and wording shared by the settings screens (screens.md §13 to §17). Pure. */

import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import type { Role } from '@/lib/types/api'
import type { SuppressionEntry } from '@/lib/types/settings'

const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 }

export const atLeast = (role: Role | null | undefined, min: Role) => Boolean(role) && RANK[role as Role] >= RANK[min]

export const ROLE_WORDS: Record<Role, { label: string; description: string }> = {
  owner: { label: 'Owner', description: 'Everything an admin can do, plus transferring ownership and deleting the organisation.' },
  admin: { label: 'Admin', description: 'Manages people, API keys, data sources and organisation settings.' },
  member: { label: 'Member', description: 'Runs searches, works with leads and lists, and adds to the suppression list.' },
}

/** The roles `viewer` may hand out: an admin moves people between member and admin; only an owner grants owner. */
export const grantableRoles = (viewer: Role | null): Role[] => (viewer === 'owner' ? ['member', 'admin', 'owner'] : viewer === 'admin' ? ['member', 'admin'] : [])

/** Whether `viewer` may change or remove someone holding `target`. Admins cannot touch owners. */
export const canManage = (viewer: Role | null, target: Role) => atLeast(viewer, 'admin') && (target !== 'owner' || viewer === 'owner')

/** Several values typed or pasted into one field: split on commas, semicolons and new lines. */
export function splitValues(text: string): string[] {
  const seen = new Set<string>()
  for (const part of text.split(/[\s,;]+/)) {
    const value = part.trim()
    if (value) seen.add(value)
  }
  return [...seen]
}

export const looksLikeEmail = (value: string) => /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)

const plural = (count: number, one: string, many: string) => `${new Intl.NumberFormat('en').format(count)} ${count === 1 ? one : many}`

/** "412 added, 9 already there, 3 not valid". Parts that are zero are left out, except "added". */
export function addedWords(result: { added: number; already: number; invalid: number }): string {
  const parts = [`${new Intl.NumberFormat('en').format(result.added)} added`]
  if (result.already > 0) parts.push(`${new Intl.NumberFormat('en').format(result.already)} already there`)
  if (result.invalid > 0) parts.push(`${new Intl.NumberFormat('en').format(result.invalid)} not valid`)
  return parts.join(', ')
}

const PROVIDERS: Record<string, string> = { hubspot: 'HubSpot', apollo: 'Apollo', clay: 'Clay', prospeo: 'Prospeo' }

/** Where a suppression entry came from, from its `origin` and `provider`. */
export function originWords(entry: Pick<SuppressionEntry, 'origin' | 'provider'>): string {
  switch (entry.origin) {
    case 'manual':
      return 'Manual'
    case 'import':
      return 'Imported'
    case 'lead_action':
      return 'Left out from a search'
    case 'integration':
      return entry.provider ? `Unsubscribed in ${PROVIDERS[entry.provider] ?? entry.provider}` : 'From a connected tool'
    case 'operator':
      return 'Added by Prospektor'
    default:
      return entry.origin.replace(/_/g, ' ')
  }
}

export const ORIGIN_OPTIONS = [
  { value: 'manual', label: 'Manual' },
  { value: 'import', label: 'Imported' },
  { value: 'lead_action', label: 'Left out from a search' },
  { value: 'integration', label: 'From a connected tool' },
  { value: 'operator', label: 'Added by Prospektor' },
]

const BROWSERS: [RegExp, string][] = [
  [/Edg\//, 'Edge'],
  [/OPR\/|Opera/, 'Opera'],
  [/Firefox\//, 'Firefox'],
  [/Chrome\//, 'Chrome'],
  [/Safari\//, 'Safari'],
]

const SYSTEMS: [RegExp, string][] = [
  [/iPhone|iPad|iPod/, 'iOS'],
  [/Android/, 'Android'],
  [/Mac OS X|Macintosh/, 'macOS'],
  [/Windows/, 'Windows'],
  [/Linux/, 'Linux'],
]

/** "Chrome on macOS" from a user agent; the words it has when only one half is recognised. */
export function deviceWords(userAgent: string | null | undefined): string {
  if (!userAgent) return 'Unknown device'
  const browser = BROWSERS.find(([pattern]) => pattern.test(userAgent))?.[1]
  const system = SYSTEMS.find(([pattern]) => pattern.test(userAgent))?.[1]
  if (browser && system) return `${browser} on ${system}`
  return browser ?? system ?? 'Unknown device'
}

/** Why an action failed, as a toast or an inline line says it (screens.md §2). */
export function reasonWords(error: unknown): string {
  if (!(error instanceof ApiError)) return UNREACHABLE_MESSAGE
  if (error.status === 429) return error.retryAfter ? `Too many requests. Try again in ${plural(error.retryAfter, 'second', 'seconds')}.` : 'Too many requests. Try again shortly.'
  return error.message
}

/** The API asks for the password again when the session is older than 15 minutes (auth.md §4). */
export const needsPassword = (error: unknown) =>
  error instanceof ApiError && ((error.code === 'validation_failed' && 'current_password' in error.fields) || error.code === 'invalid_credentials')

/** "Ask Priya Shah or Sam Okafor." from the organisation's admins and owners. */
export function askWords(names: string[]): string {
  if (names.length === 0) return ''
  const shown = names.slice(0, 3)
  const list = shown.length === 1 ? shown[0] : `${shown.slice(0, -1).join(', ')} or ${shown[shown.length - 1]}`
  return `Ask ${list}.`
}
