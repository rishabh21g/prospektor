/* Sharing a link to results (docs/adr/0017-share-links-for-results.md). The targets are plain
   addresses of the other service: nothing is loaded from it and nothing is sent until a click. */

export interface ShareChannel {
  id: 'whatsapp' | 'x' | 'linkedin' | 'facebook' | 'email'
  label: string
  href: string
}

export const EXPIRY_CHOICES = [
  { days: 1, label: '1 day' },
  { days: 7, label: '7 days' },
  { days: 30, label: '30 days' },
] as const

export const DEFAULT_EXPIRY_DAYS = 7
export const TITLE_MAX = 120

const enc = encodeURIComponent

/** One address per service, each carrying the link and, where the service takes one, a line of text. */
export function shareChannels(url: string, title: string): ShareChannel[] {
  const line = `${title}: ${url}`
  return [
    { id: 'whatsapp', label: 'WhatsApp', href: `https://wa.me/?text=${enc(line)}` },
    { id: 'x', label: 'X', href: `https://x.com/intent/post?text=${enc(title)}&url=${enc(url)}` },
    { id: 'linkedin', label: 'LinkedIn', href: `https://www.linkedin.com/sharing/share-offsite/?url=${enc(url)}` },
    { id: 'facebook', label: 'Facebook', href: `https://www.facebook.com/sharer/sharer.php?u=${enc(url)}` },
    { id: 'email', label: 'Email', href: `mailto:?subject=${enc(title)}&body=${enc(url)}` },
  ]
}

/** "dentist in Sydney" from a search's own words, cut to what a title may hold. */
export function proposedTitle(sentence: string): string {
  const text = sentence.trim().replace(/\s+/g, ' ')
  return text.length > TITLE_MAX ? `${text.slice(0, TITLE_MAX - 1).trimEnd()}…` : text
}

/** Only http and https addresses become a link on the public page: the value is a stranger's data. */
export function safeWebsite(website: string | null | undefined): string | null {
  if (!website) return null
  try {
    const parsed = new URL(website)
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null
  } catch {
    return null
  }
}

/** "smile.example" for "https://www.smile.example/". */
export function websiteLabel(website: string): string {
  try {
    return new URL(website).hostname.replace(/^www\./, '')
  } catch {
    return website
  }
}

/** One line of address from the parts a business has. */
export function addressLine(business: { address?: string | null; locality?: string | null; postcode?: string | null; region?: string | null; country?: string | null }): string {
  return [business.address, business.locality, [business.region, business.postcode].filter(Boolean).join(' '), business.country].filter(Boolean).join(', ')
}
