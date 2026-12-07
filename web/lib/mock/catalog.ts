/* Fixtures for the mock backend: a small category taxonomy and a gazetteer. Invented for walking
   the screens; the real taxonomy is docs/04-data-sources/connector-framework.md. As there, labels
   are singular and sentence case, and `path` holds ids from the top group down to the category. */

import type { Category, CategoryMatch, CategoryNode, RegionMatch } from '@/lib/types/api'
import { MockError } from './store'

type Row = [id: string, label: string, group: string, density: number, nouns: string[], aliases: string[]]

const GROUPS: Record<string, string> = {
  health: 'Health', trades: 'Trades', food: 'Food and drink', professional: 'Professional services',
  beauty: 'Beauty and wellbeing', shops: 'Shops', motoring: 'Motoring', property: 'Property',
}

const ROWS: Row[] = [
  ['dentist', 'Dentist', 'health', 0.7, ['Dental', 'Dental Care', 'Family Dentistry', 'Dental Practice', 'Smiles'], ['dental', 'tooth doctor', 'dental clinic', 'dental surgery']],
  ['orthodontist', 'Orthodontist', 'health', 0.08, ['Orthodontics', 'Braces Clinic'], ['braces', 'teeth straightening']],
  ['dental_lab', 'Dental lab', 'health', 0.03, ['Dental Laboratory', 'Dental Lab'], ['dental technician']],
  ['physiotherapist', 'Physiotherapist', 'health', 0.35, ['Physiotherapy', 'Physio'], ['physio', 'physical therapy']],
  ['optician', 'Optician', 'health', 0.25, ['Opticians', 'Eyecare'], ['optometrist', 'glasses', 'eye test']],
  ['veterinarian', 'Veterinarian', 'health', 0.18, ['Veterinary Clinic', 'Vets'], ['vet', 'animal hospital']],
  ['pharmacy', 'Pharmacy', 'health', 0.4, ['Pharmacy', 'Chemist'], ['chemist', 'drugstore']],
  ['plumber', 'Plumber', 'trades', 0.5, ['Plumbing', 'Plumbing & Heating', 'Plumbers'], ['plumbing', 'heating engineer']],
  ['electrician', 'Electrician', 'trades', 0.55, ['Electrical', 'Electricians', 'Electrical Services'], ['electrical contractor', 'sparky']],
  ['roofer', 'Roofer', 'trades', 0.2, ['Roofing', 'Roofers'], ['roofing']],
  ['builder', 'Builder', 'trades', 0.6, ['Builders', 'Construction'], ['building contractor', 'construction']],
  ['painter', 'Painter or decorator', 'trades', 0.3, ['Decorators', 'Painting'], ['decorator', 'painting']],
  ['locksmith', 'Locksmith', 'trades', 0.12, ['Locksmiths', 'Lock & Key'], ['keys', 'locks']],
  ['landscaper', 'Landscaper', 'trades', 0.22, ['Landscapes', 'Gardens'], ['gardener', 'landscaping']],
  ['restaurant', 'Restaurant', 'food', 2.4, ['Kitchen', 'Restaurant', 'Dining Room', 'Bistro'], ['eatery', 'dining']],
  ['cafe', 'Cafe', 'food', 1.8, ['Cafe', 'Coffee House', 'Espresso Bar'], ['coffee shop', 'coffee']],
  ['bakery', 'Bakery', 'food', 0.5, ['Bakery', 'Bakehouse'], ['baker', 'bread']],
  ['pub', 'Pub or bar', 'food', 1.1, ['Arms', 'Tavern', 'Bar'], ['bar', 'tavern']],
  ['caterer', 'Caterer', 'food', 0.15, ['Catering', 'Events Kitchen'], ['catering']],
  ['law_firm', 'Law firm', 'professional', 0.45, ['Legal', 'Solicitors', 'Law'], ['lawyer', 'solicitor', 'attorney', 'legal']],
  ['accountant', 'Accountant', 'professional', 0.5, ['Accounting', 'Accountants', 'Bookkeeping'], ['bookkeeper', 'tax adviser', 'cpa']],
  ['architect', 'Architect', 'professional', 0.14, ['Architects', 'Studio'], ['architecture']],
  ['marketing_agency', 'Marketing agency', 'professional', 0.2, ['Marketing', 'Creative'], ['advertising agency', 'digital agency']],
  ['insurance_broker', 'Insurance broker', 'professional', 0.16, ['Insurance', 'Brokers'], ['insurance']],
  ['hair_salon', 'Hair salon', 'beauty', 1.2, ['Hair', 'Hair Studio', 'Salon'], ['hairdresser', 'barber', 'salon']],
  ['beauty_salon', 'Beauty salon', 'beauty', 0.7, ['Beauty', 'Beauty Rooms'], ['beautician', 'nails']],
  ['gym', 'Gym', 'beauty', 0.3, ['Fitness', 'Gym'], ['fitness', 'health club']],
  ['sauna', 'Sauna', 'beauty', 0.002, ['Sauna', 'Bathhouse'], ['steam room', 'bathhouse']],
  ['florist', 'Florist', 'shops', 0.25, ['Flowers', 'Florist'], ['flowers']],
  ['bookshop', 'Bookshop', 'shops', 0.12, ['Books', 'Bookshop'], ['book store']],
  ['bike_shop', 'Bike shop', 'shops', 0.1, ['Cycles', 'Bikes'], ['bicycle shop', 'cycle shop']],
  ['car_repair', 'Car repair garage', 'motoring', 0.6, ['Motors', 'Garage', 'Auto Repair'], ['mechanic', 'garage', 'auto repair']],
  ['car_dealer', 'Car dealer', 'motoring', 0.2, ['Motor Company', 'Cars'], ['car showroom', 'dealership']],
  ['estate_agent', 'Estate agent', 'property', 0.4, ['Estates', 'Property', 'Lettings'], ['real estate agent', 'realtor', 'letting agent']],
  ['removals', 'Removal company', 'property', 0.1, ['Removals', 'Movers'], ['movers', 'moving company']],
]

const SOURCES = ['overture', 'foursquare_os', 'alltheplaces']

const groupCategory = (id: string): Category => ({ id, label: GROUPS[id], parent_id: null, path: [id], aliases: [], sources: SOURCES })
const rowCategory = ([id, label, group, , , aliases]: Row): Category => ({ id, label, parent_id: group, path: [group, id], aliases, sources: SOURCES })

const BY_ID = new Map<string, Row>(ROWS.map((row) => [row[0], row]))

export const density = (id: string) => BY_ID.get(id)?.[3] ?? 0
export const nounsFor = (id: string) => BY_ID.get(id)?.[4] ?? ['Services']
export const labelFor = (id: string) => BY_ID.get(id)?.[1] ?? id
export const categoryExists = (id: string) => BY_ID.has(id)

export function category(id: string): Category {
  const row = BY_ID.get(id)
  if (row) return rowCategory(row)
  if (GROUPS[id]) return groupCategory(id)
  throw new MockError(404, 'not_found', 'Not found.')
}

export function tree(parent: string | null): CategoryNode[] {
  if (!parent) {
    return Object.keys(GROUPS).map((id) => ({ ...groupCategory(id), child_count: ROWS.filter((row) => row[2] === id).length })).sort((a, b) => a.label.localeCompare(b.label))
  }
  if (!GROUPS[parent]) throw new MockError(404, 'not_found', 'Not found.')
  return ROWS.filter((row) => row[2] === parent).map((row) => ({ ...rowCategory(row), child_count: 0 })).sort((a, b) => a.label.localeCompare(b.label))
}

const singular = (word: string) => word.replace(/ies$/, 'y').replace(/s$/, '')

function matchOf(row: Row, q: string): CategoryMatch['match'] | null {
  const label = row[1].toLowerCase()
  const names = [label, singular(label), row[0].replace(/_/g, ' ')]
  if (names.includes(q) || names.includes(singular(q))) return 'exact'
  if (row[5].includes(q)) return 'alias'
  if (names.some((name) => name.startsWith(q)) || row[5].some((alias) => alias.startsWith(q))) return 'prefix'
  const words = q.split(/\s+/).filter((word) => word.length >= 4)
  const haystack = [...names, ...row[5]].join(' ')
  if (haystack.includes(q) || words.some((word) => haystack.includes(word.slice(0, 5)))) return 'fuzzy'
  return null
}

const RANK = { exact: 0, alias: 1, prefix: 2, fuzzy: 3 }

export function searchCategories(q: string, limit: number, area: { lat: number; lng: number; radiusKm: number } | null): CategoryMatch[] {
  const needle = q.trim().toLowerCase()
  if (!needle) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { q: 'must be at least 1 character' })
  const found: CategoryMatch[] = []
  for (const row of ROWS) {
    const match = matchOf(row, needle)
    if (match) found.push({ ...rowCategory(row), match, approx_count: area ? candidatesIn([row[0]], area.lat, area.lng, area.radiusKm) : null })
  }
  return found.sort((a, b) => RANK[a.match] - RANK[b.match] || a.label.localeCompare(b.label)).slice(0, limit)
}

type Place = RegionMatch & { density: number }

const place = (name: string, lat: number, lng: number, span: number, country: string, kind: string, density_: number): Place => ({
  name, lat, lng, bbox: [lng - span * 1.3, lat - span, lng + span * 1.3, lat + span], country, kind, density: density_,
})

const PLACES: Place[] = [
  place('Sydney, New South Wales, Australia', -33.8688, 151.2093, 0.12, 'AU', 'city', 1),
  place('Greater Sydney, New South Wales, Australia', -33.85, 151.05, 0.45, 'AU', 'administrative', 0.22),
  place('Melbourne, Victoria, Australia', -37.8136, 144.9631, 0.12, 'AU', 'city', 0.95),
  place('Austin, Travis County, Texas, United States', 30.2672, -97.7431, 0.18, 'US', 'city', 0.8),
  place('Leeds, West Yorkshire, England, United Kingdom', 53.8008, -1.5491, 0.1, 'GB', 'city', 0.6),
  place('Manchester, Greater Manchester, England, United Kingdom', 53.4808, -2.2426, 0.1, 'GB', 'city', 0.75),
  place('Bristol, England, United Kingdom', 51.4545, -2.5879, 0.09, 'GB', 'city', 0.55),
  place('Thirsk, North Yorkshire, England, United Kingdom', 54.2327, -1.3413, 0.03, 'GB', 'town', 0.05),
  place('Dublin, County Dublin, Ireland', 53.3498, -6.2603, 0.1, 'IE', 'city', 0.7),
  place('Toronto, Ontario, Canada', 43.6532, -79.3832, 0.15, 'CA', 'city', 0.9),
  place('Auckland, New Zealand', -36.8509, 174.7645, 0.12, 'NZ', 'city', 0.5),
  place('Portland, Multnomah County, Oregon, United States', 45.5152, -122.6784, 0.12, 'US', 'city', 0.6),
  place('Lyon, Auvergne-Rhône-Alpes, France', 45.764, 4.8357, 0.08, 'FR', 'city', 0.65),
  place('Delhi, India', 28.6517, 77.2219, 0.25, 'IN', 'city', 1),
  place('Mumbai, Maharashtra, India', 19.076, 72.8777, 0.2, 'IN', 'city', 1),
  place('Bengaluru, Karnataka, India', 12.9716, 77.5946, 0.2, 'IN', 'city', 0.95),
  place('London, Greater London, England, United Kingdom', 51.5074, -0.1278, 0.25, 'GB', 'city', 1),
  place('New York, United States', 40.7128, -74.006, 0.25, 'US', 'city', 1),
  place('Berlin, Germany', 52.52, 13.405, 0.2, 'DE', 'city', 0.9),
]

export function resolveRegions(q: string, limit: number): RegionMatch[] {
  const needle = q.trim().toLowerCase()
  if (needle.length < 3) throw new MockError(422, 'validation_failed', 'Check the highlighted fields.', { q: 'must be at least 3 characters' })
  const point = needle.match(/^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$/)
  if (point) {
    const [lat, lng] = [Number(point[1]), Number(point[2])]
    return [{ name: `${lat}, ${lng}`, lat, lng, bbox: [lng - 0.1, lat - 0.1, lng + 0.1, lat + 0.1], country: null, kind: 'point' }]
  }
  const starts = PLACES.filter((entry) => entry.name.toLowerCase().startsWith(needle))
  const contains = PLACES.filter((entry) => !starts.includes(entry) && entry.name.toLowerCase().includes(needle))
  const found = [...starts, ...contains].slice(0, limit).map(({ name, lat, lng, bbox, country, kind }) => ({ name, lat, lng, bbox, country, kind }))
  if (found.length === 0) throw new MockError(422, 'region_not_found', `We could not find a place called "${q.trim()}".`)
  return found
}

export function placeFor(region: string): Place {
  const point = region.match(/^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$/)
  if (point) {
    const [lat, lng] = [Number(point[1]), Number(point[2])]
    const nearest = [...PLACES].sort((a, b) => Math.hypot(a.lat - lat, a.lng - lng) - Math.hypot(b.lat - lat, b.lng - lng))[0]
    const near = Math.hypot(nearest.lat - lat, nearest.lng - lng) < 1
    return { ...place(region, lat, lng, 0.1, near ? (nearest.country ?? 'GB') : 'GB', 'point', near ? nearest.density : 0.05), country: near ? nearest.country : null }
  }
  const found = PLACES.find((entry) => entry.name.toLowerCase() === region.trim().toLowerCase()) ?? PLACES.find((entry) => entry.name.toLowerCase().startsWith(region.trim().toLowerCase()))
  if (!found) throw new MockError(422, 'region_not_found', `We could not find a place called "${region}".`, { region: 'No place by that name was found.' })
  return found
}

/** How many businesses of these categories the "lake" holds in an area. Deterministic. */
export function candidatesIn(categories: string[], lat: number, lng: number, radiusKm: number | null, areaKm2?: number): number {
  const nearest = [...PLACES].sort((a, b) => Math.hypot(a.lat - lat, a.lng - lng) - Math.hypot(b.lat - lat, b.lng - lng))[0]
  const local = Math.hypot(nearest.lat - lat, nearest.lng - lng) < 1 ? nearest.density : 0.05
  const area = radiusKm === null ? (areaKm2 ?? 2000) : Math.PI * radiusKm * radiusKm
  // Density thins out away from the centre, so a wide radius does not grow with its full area.
  const reach = radiusKm === null ? 1 : Math.min(1, 12 / Math.max(radiusKm, 1)) ** 0.9
  return Math.floor(categories.reduce((sum, id) => sum + density(id), 0) * area * local * reach)
}
