import type { Contact, Job } from './api'

const NUMBER = new Intl.NumberFormat('en-US')

export function count(value: number): string {
  return NUMBER.format(value)
}

export function credits(value: number): string {
  return `${NUMBER.format(value)} ${Math.abs(value) === 1 ? 'credit' : 'credits'}`
}

const DATE_TIME = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
const TIME = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
const DATE = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

export function dateTime(iso: string): string {
  return DATE_TIME.format(new Date(iso))
}

export function clock(iso: string): string {
  return TIME.format(new Date(iso))
}

/** An ISO date (no time) such as a contact's `fetched`. */
export function day(iso: string): string {
  const parsed = new Date(iso.length === 10 ? `${iso}T00:00:00` : iso)
  return Number.isNaN(parsed.getTime()) ? iso : DATE.format(parsed)
}

export function duration(fromIso: string, toIso: string): string {
  const seconds = Math.max(0, Math.round((new Date(toIso).getTime() - new Date(fromIso).getTime()) / 1000))
  if (seconds < 60) return `${seconds}s`
  const minutes = Math.floor(seconds / 60)
  return `${minutes}m ${String(seconds % 60).padStart(2, '0')}s`
}

/** "dentist in Austin, Texas, within 25 km" */
export function searchTitle(job: Pick<Job, 'params'>): string {
  const { category, region, radius_km } = job.params
  return `${category} in ${region}${radius_km ? `, within ${radius_km} km` : ''}`
}

export function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

export function pathOf(url: string): string {
  try {
    const parsed = new URL(url)
    return parsed.pathname + parsed.search || '/'
  } catch {
    return url
  }
}

/** Where a contact value came from, in the words the CSV and the landing page use. */
export type Provenance = 'overture' | 'overture+site' | 'page'

export function provenance(contact: Contact): Provenance {
  if (contact.source === 'crawl') return 'page'
  return contact.confirmed ? 'overture+site' : 'overture'
}

export const PROVENANCE_LABEL: Record<Provenance, string> = {
  overture: 'dataset',
  'overture+site': 'dataset, confirmed on site',
  page: 'found on site',
}
