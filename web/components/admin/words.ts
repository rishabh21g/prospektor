/* What the Admin tables and the grant form say and accept. Pure. */

import type { AdminUser } from '@/lib/types/api'

export const REASON_MIN = 3
export const REASON_MAX = 200

/** A whole number of credits above zero, or null. The server holds the upper bound. */
export function parseAmount(text: string): number | null {
  const trimmed = text.trim()
  if (!/^\d{1,9}$/.test(trimmed)) return null
  const amount = Number(trimmed)
  return amount > 0 ? amount : null
}

export const reasonFits = (reason: string) => reason.trim().length >= REASON_MIN && reason.trim().length <= REASON_MAX

/** Disabled wins: a disabled account's verification no longer matters to the reader. */
export const userState = (user: Pick<AdminUser, 'disabled' | 'email_verified'>) => (user.disabled ? 'Disabled' : user.email_verified ? 'Verified' : 'Not verified')

export const membershipWords = (user: Pick<AdminUser, 'memberships'>) => user.memberships.map((held) => `${held.org_name} (${held.role})`).join(', ') || 'No organisation'
