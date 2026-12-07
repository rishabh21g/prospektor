/* Everything here is invented for the demo: the businesses, the localities, the
   .example domains and the phone numbers (drawn from ranges reserved for fiction). */

/** Where a value came from, in the words the CSV uses. */
export type SourceKind = 'overture' | 'overture+site' | 'page'

export interface Sourced {
  value: string
  source: SourceKind
  /** For `page`: the path the value was found on. */
  page?: string
}

export type EmailKind = 'generic' | 'personal' | 'other'

export interface SampleLead {
  id: string
  name: string
  locality: string
  /** Distance from the region centre, km, and compass bearing in degrees. */
  km: number
  bearing: number
  website?: string
  phone?: Sourced
  email?: Sourced & { kind: EmailKind }
}

export interface Preset {
  id: string
  trade: string
  region: string
  label: string
  /** Rotates the shared illustrative coastline so each preset reads as a different place. */
  turn: number
  seed: number
  leads: SampleLead[]
}

export const RADIUS = { min: 5, max: 50, step: 5, initial: 25 } as const

export const PRESETS: Preset[] = [
  {
    id: 'sydney',
    trade: 'dentist',
    region: 'Sydney NSW',
    label: 'Dentists, Sydney NSW',
    turn: 0,
    seed: 11,
    leads: [
      { id: 's1', name: 'Harbourline Dental', locality: 'Quay Row', km: 3, bearing: 300, website: 'harbourlinedental.example', phone: { value: '(02) 5550 0142', source: 'overture+site' }, email: { value: 'reception@harbourlinedental.example', kind: 'generic', source: 'overture+site' } },
      { id: 's2', name: 'Fig Tree Family Dentists', locality: 'Wattle Flat', km: 8, bearing: 215, website: 'figtreedentists.example', phone: { value: '(02) 5550 0178', source: 'overture' }, email: { value: 'info@figtreedentists.example', kind: 'generic', source: 'page', page: '/contact' } },
      { id: 's3', name: 'Tessellate Orthodontics', locality: 'Mill Point', km: 12, bearing: 262, website: 'tessellateortho.example', phone: { value: '(02) 5550 0119', source: 'overture+site' }, email: { value: 'reception@tessellateortho.example', kind: 'generic', source: 'page', page: '/about' } },
      { id: 's4', name: 'Saltbush Dental Studio', locality: 'Kestrel Bay', km: 17, bearing: 170, website: 'saltbushdental.example', phone: { value: '(02) 5550 0163', source: 'overture' } },
      { id: 's5', name: 'Lantern Street Dental', locality: 'Lantern Hill', km: 22, bearing: 330, website: 'lanternstreetdental.example', phone: { value: '(02) 5550 0107', source: 'overture+site' }, email: { value: 'hello@lanternstreetdental.example', kind: 'generic', source: 'overture' } },
      { id: 's6', name: 'Ironbark Smiles', locality: 'Ironbark Ridge', km: 28, bearing: 245, website: 'ironbarksmiles.example', phone: { value: '(02) 5550 0191', source: 'page', page: '/contact' }, email: { value: 'bookings@ironbarksmiles.example', kind: 'generic', source: 'page', page: '/contact' } },
      { id: 's7', name: 'Low Tide Dental', locality: 'Pelican Reach', km: 34, bearing: 195, phone: { value: '(02) 5550 0155', source: 'overture' } },
      { id: 's8', name: 'Ridgeway Dental Care', locality: 'Upper Ridgeway', km: 43, bearing: 290, website: 'ridgewaydental.example', phone: { value: '(02) 5550 0136', source: 'overture+site' }, email: { value: 'practice@ridgewaydental.example', kind: 'other', source: 'overture+site' } },
    ],
  },
  {
    id: 'london',
    trade: 'plumber',
    region: 'London',
    label: 'Plumbers, London',
    turn: 118,
    seed: 23,
    leads: [
      { id: 'l1', name: 'Copperbend Plumbing', locality: 'Tanner Gate', km: 4, bearing: 40, website: 'copperbend.example', phone: { value: '020 7946 0321', source: 'overture+site' }, email: { value: 'jobs@copperbend.example', kind: 'generic', source: 'page', page: '/contact' } },
      { id: 'l2', name: 'Stopcock & Sons', locality: 'Marrow Lane', km: 7, bearing: 130, website: 'stopcockandsons.example', phone: { value: '020 7946 0388', source: 'overture' } },
      { id: 'l3', name: 'Northbank Heating & Drains', locality: 'Northbank', km: 11, bearing: 350, website: 'northbankheating.example', phone: { value: '020 7946 0350', source: 'overture+site' }, email: { value: 'office@northbankheating.example', kind: 'generic', source: 'page', page: '/about-us' } },
      { id: 'l4', name: 'Ladle Street Plumbers', locality: 'Ladle Street', km: 16, bearing: 75, website: 'ladlestreetplumbers.example', phone: { value: '020 7946 0307', source: 'page', page: '/contact' }, email: { value: 'info@ladlestreetplumbers.example', kind: 'generic', source: 'overture' } },
      { id: 'l5', name: 'Wren & Weir Pipeworks', locality: 'Weir Common', km: 21, bearing: 160, website: 'wrenweir.example', phone: { value: '020 7946 0374', source: 'overture' }, email: { value: 'office@wrenweir.example', kind: 'generic', source: 'overture+site' } },
      { id: 'l6', name: 'Greywater Services', locality: 'Hollow Marsh', km: 27, bearing: 20, phone: { value: '020 7946 0399', source: 'overture' } },
      { id: 'l7', name: 'Elbow Joint Plumbing', locality: 'Candlewick', km: 33, bearing: 100, website: 'elbowjoint.example', phone: { value: '020 7946 0312', source: 'overture+site' }, email: { value: 'team@elbowjoint.example', kind: 'other', source: 'page', page: '/contact' } },
      { id: 'l8', name: 'Kiln Road Boilers', locality: 'Kiln Road', km: 41, bearing: 55, website: 'kilnroadboilers.example', phone: { value: '020 7946 0366', source: 'overture' }, email: { value: 'enquiries@kilnroadboilers.example', kind: 'generic', source: 'overture' } },
    ],
  },
  {
    id: 'austin',
    trade: 'electrician',
    region: 'Austin TX',
    label: 'Electricians, Austin TX',
    turn: 236,
    seed: 37,
    leads: [
      { id: 'a1', name: 'Live Oak Electric', locality: 'Cedar Hollow', km: 2, bearing: 120, website: 'liveoakelectric.example', phone: { value: '(512) 555-0114', source: 'overture+site' }, email: { value: 'service@liveoakelectric.example', kind: 'generic', source: 'overture+site' } },
      { id: 'a2', name: 'Bluebonnet Wiring Co.', locality: 'Pecan Flats', km: 9, bearing: 20, website: 'bluebonnetwiring.example', phone: { value: '(512) 555-0162', source: 'overture' }, email: { value: 'estimates@bluebonnetwiring.example', kind: 'other', source: 'page', page: '/contact' } },
      { id: 'a3', name: 'Breakerbox Brothers', locality: 'Limestone Creek', km: 13, bearing: 250, website: 'breakerboxbros.example', phone: { value: '(512) 555-0188', source: 'overture+site' } },
      { id: 'a4', name: 'Longhorn Panel & Light', locality: 'Mesa Verde Row', km: 18, bearing: 330, website: 'longhornpanel.example', phone: { value: '(512) 555-0139', source: 'page', page: '/contact' }, email: { value: 'office@longhornpanel.example', kind: 'generic', source: 'page', page: '/contact' } },
      { id: 'a5', name: 'Hill Country Electrical', locality: 'Quarry Bend', km: 24, bearing: 290, website: 'hillcountryelectrical.example', phone: { value: '(512) 555-0171', source: 'overture' }, email: { value: 'info@hillcountryelectrical.example', kind: 'generic', source: 'overture' } },
      { id: 'a6', name: 'Switchgrass Electric', locality: 'Switchgrass', km: 30, bearing: 75, phone: { value: '(512) 555-0125', source: 'overture' } },
      { id: 'a7', name: 'Amp & Anchor', locality: 'Barton Shoals', km: 36, bearing: 200, website: 'ampandanchor.example', phone: { value: '(512) 555-0150', source: 'overture+site' }, email: { value: 'dispatch@ampandanchor.example', kind: 'other', source: 'overture+site' } },
      { id: 'a8', name: 'Caliche Road Electric', locality: 'Caliche Road', km: 45, bearing: 150, website: 'calicheroadelectric.example', phone: { value: '(512) 555-0197', source: 'overture' }, email: { value: 'hello@calicheroadelectric.example', kind: 'generic', source: 'page', page: '/contact-us' } },
    ],
  },
]

/* Map geometry: a 480 x 400 sheet with the region centre in the middle. */
export const MAP = { width: 480, height: 400, cx: 240, cy: 200, pxPerKm: 3.7 } as const

export interface Pin {
  id: string
  x: number
  y: number
  km: number
  /** Set when the pin belongs to one of the listed sample rows. */
  leadId?: string
}

const round = (value: number) => Math.round(value * 10) / 10

function place(km: number, bearing: number) {
  const angle = ((bearing - 90) * Math.PI) / 180
  return { x: round(MAP.cx + km * MAP.pxPerKm * Math.cos(angle)), y: round(MAP.cy + km * MAP.pxPerKm * Math.sin(angle)) }
}

/** A small deterministic generator, so server and client draw the same pins. */
function lcg(seed: number) {
  let state = seed
  return () => {
    state = (state * 1664525 + 1013904223) % 4294967296
    return state / 4294967296
  }
}

const UNNAMED_PINS = 34

/** The listed rows plus unnamed pins, so the territory looks populated. */
export function pinsFor(preset: Preset): Pin[] {
  const random = lcg(preset.seed)
  const named = preset.leads.map((lead) => ({ id: lead.id, leadId: lead.id, km: lead.km, ...place(lead.km, lead.bearing) }))
  const unnamed = Array.from({ length: UNNAMED_PINS }, (_, index) => {
    // Square-root spread keeps density even across the disc; clustering comes from the bearing bias.
    const km = Math.round(2 + Math.sqrt(random()) * 50)
    const bearing = preset.leads[index % preset.leads.length]!.bearing + (random() - 0.5) * 150
    return { id: `${preset.id}-p${index}`, km, ...place(km, bearing) }
  }).filter((pin) => pin.x > 12 && pin.x < MAP.width - 12 && pin.y > 12 && pin.y < MAP.height - 12)
  return [...named, ...unnamed]
}

export function commandFor(preset: Preset, radius: number) {
  return `prospektor search "${preset.trade}" --region "${preset.region}" --radius ${radius}km`
}
