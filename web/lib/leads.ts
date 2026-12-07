/* Reading a lead: which contact is the best one, and each value once with every source that
   supplied it (api-v2.md §8: a value several sources supplied appears once per source). */

import type { Contact } from '@/lib/types/api'

function rank(contact: Contact): number {
  let score = 0
  if (contact.verification === 'ok') score += 8
  if (contact.verification === 'invalid' || contact.verification === 'disposable') score -= 8
  if (contact.confirmed) score += 4
  if (contact.kind === 'generic') score += 2
  if (contact.source === 'site_crawl') score += 1
  return score
}

export interface ContactGroup {
  value: string
  /** The strongest record of this value; the others are the same value from other sources. */
  best: Contact
  sources: Contact[]
  /** A directory value that was also seen on the business's own website. */
  confirmed: boolean
}

/** One entry per distinct value, best first. Order among equals is the API's. */
export function groupContacts(contacts: readonly Contact[]): ContactGroup[] {
  const groups = new Map<string, Contact[]>()
  for (const contact of contacts) groups.set(contact.value, [...(groups.get(contact.value) ?? []), contact])
  return [...groups.entries()]
    .map(([value, sources]) => {
      const best = sources.reduce((a, b) => (rank(b) > rank(a) ? b : a))
      return { value, best, sources, confirmed: sources.some((source) => source.confirmed) }
    })
    .map((group, index) => ({ group, index }))
    .sort((a, b) => rank(b.group.best) - rank(a.group.best) || a.index - b.index)
    .map(({ group }) => group)
}

/** The value a table cell shows, and how many others there are. */
export function bestContact(contacts: readonly Contact[]): { best: Contact; more: number } | null {
  if (contacts.length === 0) return null
  const groups = groupContacts(contacts)
  return { best: groups[0].best, more: groups.length - 1 }
}
