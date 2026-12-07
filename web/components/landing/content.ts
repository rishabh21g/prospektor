/* What the landing page says, in one place. Every claim is true of the code or of .env.example
   today. Businesses, domains and numbers in the mocks are invented example data. */

import type { ProviderId } from '@/components/brand/provider-icon'

/** `v1`: the API-key app. `v2`: accounts and sign-up (PROSPEKTOR_WEB_V2). */
export type Release = 'v1' | 'v2'

export const SITE_NAME = 'Prospektor'
export const TITLE = 'Prospektor: local business lists with a way in'
export const DESCRIPTION =
  'Open-source and self-hostable. Name a region and a business category; get a deduplicated list of local businesses with website, phone and email, and where each value came from.'

export const REPO_URL = 'https://github.com/rishabh21g/prospektor'
export const DOCS_HREF = '/docs'
export const SELF_HOST_HREF = '/docs/self-hosting'
export const DATA_LICENSES_HREF = '/docs/reference/data-licenses'

/** A hosted instance the page links to, when the build names one. */
export const HOSTED_URL = (process.env.NEXT_PUBLIC_HOSTED_URL ?? '').trim() || null

export interface Journey {
  signIn: { label: string; href: string }
  /** A line under the hosted card's button, when there is something true to say. */
  note: string | null
}

export function journey(release: Release, signupCredits: number | null): Journey {
  if (release === 'v2') {
    return {
      signIn: { label: 'Sign in', href: '/login' },
      note: signupCredits ? `A new account starts with ${signupCredits.toLocaleString('en')} credits.` : null,
    }
  }
  return { signIn: { label: 'Open the app', href: '/app' }, note: null }
}

/* ── Hero ── */

export const HERO = {
  eyebrow: 'Open source · AGPL-3.0',
  lead: 'Every local business,',
  accent: 'with a way in.',
  sub: 'Name a region and a trade. Get a clean list with website, phone and email, and where each one came from.',
}

/* Fictional businesses for the drifting texture behind the hero. */
const RECORD_NAMES = [
  ['Harbour Dental', 'harbourdental', '+61 2 5550 0142', 'overture'],
  ['Northgate Freight', 'northgatefreight', '+44 161 496 0142', 'foursquare_os'],
  ['Copper Kettle Bakery', 'copperkettle', '+1 512 555 0188', 'site_crawl'],
  ['Lindqvist Physio', 'lindqvistphysio', '+46 8 555 012 31', 'overture'],
  ['Saltmarsh Accounting', 'saltmarsh', '+61 3 5550 0167', 'alltheplaces'],
  ['Blue Fern Vets', 'bluefernvets', '+64 9 555 0123', 'overture'],
  ['Orchard Lane Optics', 'orchardlane', '+44 20 7946 0958', 'site_crawl'],
  ['Mesa Ridge Plumbing', 'mesaridge', '+1 602 555 0119', 'google_places'],
  ['Kestrel IT Services', 'kestrelit', '+353 1 555 0172', 'foursquare_os'],
  ['Juniper Legal', 'juniperlegal', '+61 7 5550 0134', 'overture'],
  ['Atlas Print Works', 'atlasprint', '+1 312 555 0147', 'site_crawl'],
  ['Pebble Bay Cafe', 'pebblebay', '+61 2 5550 0199', 'overture'],
] as const

export const HERO_RECORDS: readonly string[] = RECORD_NAMES.map(
  ([name, domain, phone, source]) => `{"name":"${name}","website":"${domain}.example","phone":"${phone}","email":"hello@${domain}.example","source":"${source}"}`,
)

/* ── Running it: one command per surface ── */

export interface Command {
  id: 'mcp' | 'cli' | 'api' | 'docker'
  label: string
  title: string
  /** As shown, one entry per line. */
  lines: string[]
  /** What the copy button copies. */
  copy: string
}

const FROM_GIT = 'uvx --from git+https://github.com/rishabh21g/prospektor'

const API_LINES = [
  'curl -X POST "$PROSPEKTOR_URL/api/v2/searches" \\',
  '  -H "Authorization: Bearer $PROSPEKTOR_KEY" \\',
  '  -H "Content-Type: application/json" \\',
  `  -d '{"category": "dentist", "region": "Sydney NSW", "radius_km": 25}'`,
]

export const COMMANDS: readonly Command[] = [
  {
    id: 'mcp',
    label: 'MCP',
    title: 'Add it to Claude Code',
    lines: ['claude mcp add prospektor -- \\', `  ${FROM_GIT} prospektor-mcp`],
    copy: `claude mcp add prospektor -- ${FROM_GIT} prospektor-mcp`,
  },
  {
    id: 'cli',
    label: 'CLI',
    title: 'Search from a terminal',
    lines: [`${FROM_GIT} \\`, '  prospektor search "dentist" --region "Sydney NSW" \\', '  --radius 25km --out dentists.csv'],
    copy: `${FROM_GIT} prospektor search "dentist" --region "Sydney NSW" --radius 25km --out dentists.csv`,
  },
  { id: 'api', label: 'API', title: 'Start a search over HTTP', lines: API_LINES, copy: API_LINES.join('\n') },
  {
    id: 'docker',
    label: 'Docker',
    title: 'Run the whole stack',
    lines: ['git clone https://github.com/rishabh21g/prospektor', 'cd prospektor && cp .env.example .env', 'docker compose up -d'],
    copy: 'git clone https://github.com/rishabh21g/prospektor\ncd prospektor && cp .env.example .env\ndocker compose up -d',
  },
]

/* ── Sources ticker ── */

export const OPEN_SOURCES: readonly { name: string; icon: ProviderId }[] = [
  { name: 'Overture Maps', icon: 'overture' },
  { name: 'Foursquare OS Places', icon: 'foursquare' },
  { name: 'AllThePlaces', icon: 'alltheplaces' },
  { name: 'OpenStreetMap', icon: 'openstreetmap' },
  { name: 'Google Places (your key)', icon: 'googleplaces' },
  { name: 'The business’s own website', icon: 'website' },
  { name: 'Company registers (planned)', icon: 'registers' },
]

/* ── Sections ── */

export interface SectionCopy {
  id: string
  eyebrow?: string
  lead: string
  accent: string
  body: string
}

export const HOW: SectionCopy = {
  id: 'how',
  eyebrow: 'How it works',
  lead: 'From a place on the map',
  accent: 'to a list.',
  body: 'Prospektor reads open place data for the region you name, then each business’s own website. Your keys fill what is still missing.',
}

export interface FlowStep {
  number: string
  title: string
  caption: string
}

export const FLOW_STEPS: readonly FlowStep[] = [
  { number: '01', title: 'Discover', caption: 'Every match in the region.' },
  { number: '02', title: 'Crawl', caption: 'Read each business’s website.' },
  { number: '03', title: 'Enrich', caption: 'Missing emails, cheapest first.' },
  { number: '04', title: 'Deliver', caption: 'CSV, JSON or your CRM.' },
]

export const FLOW = {
  sourcesLabel: 'Open data',
  bump: 'Verified',
  bumpAlt: 'or as found',
  endTitle: 'Your list, in your tools',
  endNote: 'csv · json · crm',
  loop: 'The next search reuses every site already read',
}

export const FLOW_SOURCES: readonly { name: string; icon: ProviderId }[] = [
  { name: 'Overture Maps', icon: 'overture' },
  { name: 'Foursquare OS', icon: 'foursquare' },
  { name: 'AllThePlaces', icon: 'alltheplaces' },
  { name: 'OpenStreetMap', icon: 'openstreetmap' },
  { name: 'Google Places', icon: 'googleplaces' },
  { name: 'Websites', icon: 'website' },
]

export const STEPS = [
  { id: 'discover', number: '01', label: 'Discover' },
  { id: 'crawl', number: '02', label: 'Crawl' },
  { id: 'enrich', number: '03', label: 'Enrich' },
  { id: 'deliver', number: '04', label: 'Deliver' },
  { id: 'developers', number: '05', label: 'Developers' },
] as const

export const DISCOVER: SectionCopy = {
  id: 'discover',
  lead: 'Every business',
  accent: 'in the region.',
  body: 'Open place datasets for the region you name, the same business listed twice merged into one, and the source of every value kept.',
}

export const DISCOVER_MOCK = {
  query: 'Dentists · Sydney NSW',
  stats: [
    { label: 'Found', value: 1469, suffix: '', note: 'businesses', highlight: false },
    { label: 'With website', value: 95, suffix: '%', note: '1,396 of 1,469', highlight: false },
    { label: 'With email', value: 77, suffix: '%', note: '1,131 of 1,469', highlight: true },
  ],
  listTitle: 'Best matches',
  listMeta: '4 of 1,469 · place confidence',
  rows: [
    { name: 'Harbour Dental', sub: 'Dentist · Pyrmont', source: 'overture', confidence: 96, contact: 'Email' },
    { name: 'Smile Street Dental', sub: 'Dentist · Newtown', source: 'foursquare_os', confidence: 91, contact: 'Email' },
    { name: 'Bondi Family Dentists', sub: 'Dentist · Bondi', source: 'alltheplaces', confidence: 84, contact: 'Phone' },
    { name: 'Northshore Dental Care', sub: 'Dentist · Chatswood', source: 'overture', confidence: 72, contact: 'Phone' },
  ],
} as const

export const CRAWL: SectionCopy = {
  id: 'crawl',
  lead: 'Read the site,',
  accent: 'not a guess.',
  body: 'Each business’s home, contact and about pages are fetched once, where robots.txt allows. Every phone and email keeps the page it was found on.',
}

export const CRAWL_MOCK = {
  site: 'harbourdental.example',
  meta: '4 pages · robots.txt read',
  rows: [
    { mark: '+', path: '/contact', value: 'hello@harbourdental.example', note: 'email' },
    { mark: '+', path: '/', value: '+61 2 5550 0142', note: 'phone confirmed' },
    { mark: '+', path: '/about', value: 'nothing new', note: '' },
    { mark: '−', path: '/careers', value: 'disallowed by robots.txt', note: '' },
  ],
  why: 'A value without a page is a guess. Prospektor keeps the page, so you can check it.',
  resultLabel: 'Emails, this search',
  result: { found: 1131, of: 1469 },
  // 32 businesses: d = email from the place data, f = found on the website, e = none yet.
  grid: 'dfdffefdffefdffefdfeffdfedffedfe',
}

export const ENRICH: SectionCopy = {
  id: 'enrich',
  lead: 'Fill the gaps,',
  accent: 'cheapest first.',
  body: 'When the website has no email, the finders you have keys for are asked in turn. The first verified answer ends the chain, so a dearer provider is paid only when a cheaper one came back empty.',
}

export type WaterfallState = 'miss' | 'hit' | 'skipped'

export interface WaterfallStep {
  name: string
  icon: ProviderId
  cost: string
  state: WaterfallState
}

export const WATERFALL_LEAD = { name: 'Saltmarsh Accounting', domain: 'saltmarsh.example' }

export const WATERFALL: readonly WaterfallStep[] = [
  { name: 'Website crawl', icon: 'website', cost: 'free', state: 'miss' },
  { name: 'Icypeas', icon: 'icypeas', cost: 'your key', state: 'miss' },
  { name: 'Hunter', icon: 'hunter', cost: 'your key', state: 'hit' },
  { name: 'Prospeo', icon: 'prospeo', cost: 'your key', state: 'skipped' },
  { name: 'Findymail', icon: 'findymail', cost: 'your key', state: 'skipped' },
  { name: 'Anymail Finder', icon: 'anymailfinder', cost: 'your key', state: 'skipped' },
]

export const VERIFIERS: readonly { name: string; icon: ProviderId }[] = [
  { name: 'MillionVerifier', icon: 'millionverifier' },
  { name: 'ZeroBounce', icon: 'zerobounce' },
  { name: 'NeverBounce', icon: 'neverbounce' },
]

export const DELIVER: SectionCopy = {
  id: 'deliver',
  lead: 'Send it where',
  accent: 'you work.',
  body: 'Download the list, push it to your CRM, or read it from code. A source column sits beside every phone and email.',
}

export type DestinationStatus = 'available' | 'testing' | 'planned'

export interface DeliverRoute {
  title: string
  caption: string
  chips: { label: string; icon?: ProviderId; live?: boolean }[]
}

export const DELIVER_ROUTES: readonly DeliverRoute[] = [
  { title: 'Download', caption: 'One row per business.', chips: [{ label: 'dentists.csv', icon: 'csv' }, { label: 'json', icon: 'json' }] },
  {
    title: 'CRM',
    caption: 'Companies and contacts, matched first.',
    chips: [
      { label: 'HubSpot', icon: 'hubspot', live: true },
      { label: 'Apollo', icon: 'apollo' },
      { label: 'Clay', icon: 'clay' },
    ],
  },
  { title: 'API', caption: 'Read the rows from your own code.', chips: [{ label: 'GET /searches/{id}/leads' }] },
]

export const DELIVER_RESULT = {
  title: 'In HubSpot',
  lead: '1,084 companies,',
  tail: '1,131 contacts.',
  note: 'Each one keeps where its email came from.',
}

export const BYOK: SectionCopy = {
  id: 'keys',
  eyebrow: 'Bring your own keys',
  lead: 'Paid providers are',
  accent: 'optional.',
  body: 'Prospektor runs on open data alone. Add a key and that provider joins the chain; leave it out and the step is skipped.',
}

export interface KeyGroup {
  title: string
  caption: string
  items: { name: string; icon: ProviderId; env?: string }[]
}

export const KEY_GROUPS: readonly KeyGroup[] = [
  {
    title: 'Email finders',
    caption: 'Asked in turn, cheapest first.',
    items: [
      { name: 'Icypeas', icon: 'icypeas', env: 'PROSPEKTOR_ICYPEAS_API_KEY' },
      { name: 'Hunter', icon: 'hunter', env: 'PROSPEKTOR_HUNTER_API_KEY' },
      { name: 'Prospeo', icon: 'prospeo', env: 'PROSPEKTOR_PROSPEO_API_KEY' },
      { name: 'Findymail', icon: 'findymail', env: 'PROSPEKTOR_FINDYMAIL_API_KEY' },
      { name: 'Anymail Finder', icon: 'anymailfinder', env: 'PROSPEKTOR_ANYMAILFINDER_API_KEY' },
    ],
  },
  {
    title: 'Verifiers and discovery',
    caption: 'Check an address. Find more places.',
    items: [
      { name: 'MillionVerifier', icon: 'millionverifier', env: 'PROSPEKTOR_MILLIONVERIFIER_API_KEY' },
      { name: 'ZeroBounce', icon: 'zerobounce', env: 'PROSPEKTOR_ZEROBOUNCE_API_KEY' },
      { name: 'NeverBounce', icon: 'neverbounce', env: 'PROSPEKTOR_NEVERBOUNCE_API_KEY' },
      { name: 'Google Places', icon: 'googleplaces', env: 'PROSPEKTOR_GOOGLE_PLACES_API_KEY' },
      { name: 'Serper', icon: 'serper', env: 'PROSPEKTOR_SERPER_API_KEY' },
      { name: 'Brave Search', icon: 'brave', env: 'PROSPEKTOR_BRAVE_API_KEY' },
    ],
  },
  {
    title: 'AI',
    caption: 'Score leads and draft openers.',
    items: [
      { name: 'Anthropic', icon: 'anthropic', env: 'PROSPEKTOR_ANTHROPIC_API_KEY' },
      { name: 'OpenAI-compatible', icon: 'openai', env: 'PROSPEKTOR_OPENAI_API_KEY' },
      { name: 'OpenRouter', icon: 'openrouter', env: 'PROSPEKTOR_AI_BASE_URL' },
      { name: 'Ollama', icon: 'ollama', env: 'PROSPEKTOR_AI_BASE_URL' },
    ],
  },
]

export const DEVELOPERS: SectionCopy = {
  id: 'developers',
  lead: 'Run it from',
  accent: 'anywhere.',
  body: 'The same search runs from an AI agent over MCP, from your terminal, from the HTTP API, or as a stack on your own server. The CLI and MCP server need no account.',
}

export const HOSTING: SectionCopy = {
  id: 'hosting',
  eyebrow: 'Two ways to run it',
  lead: 'Hosted or',
  accent: 'self-hosted.',
  body: 'The same code either way.',
}

export const HOSTED_POINTS = ['Nothing to install', 'Credits per business found', 'Search from the browser']
export const SELF_HOSTED_POINTS = ['One Docker Compose stack', 'Your keys, your database', 'AGPL-3.0, no account needed']

/* ── Questions ── */

export interface Question {
  id: string
  ask: string
  answer: string
}

export const FAQ_COPY: SectionCopy = {
  id: 'questions',
  eyebrow: 'Questions',
  lead: 'Before you',
  accent: 'start.',
  body: '',
}

export const QUESTIONS: readonly Question[] = [
  {
    id: 'open-source',
    ask: 'Is it open source?',
    answer: 'Yes. The API, workers, web app, CLI and MCP server are all AGPL-3.0, in one repository on GitHub.',
  },
  {
    id: 'keys',
    ask: 'Do I need API keys?',
    answer: 'No. A search runs on open place data and each business’s own website. Keys for finders, verifiers, Google Places or an AI model are optional, and each adds one step.',
  },
  {
    id: 'sources',
    ask: 'Where does the data come from?',
    answer: 'Open datasets such as Overture Maps, Foursquare OS Places and AllThePlaces, then the business’s own website. Every phone and email in a row says which source it came from.',
  },
  {
    id: 'self-host',
    ask: 'Can I self-host?',
    answer: 'Yes. Copy .env.example to .env and run docker compose up. The self-hosting guide in the docs walks through the rest.',
  },
  {
    id: 'suppression',
    ask: 'How is data I don’t want handled?',
    answer: 'Add an address or a whole domain to your suppression list and it is left out of every later result. Personal-looking emails are dropped unless you ask for them.',
  },
]

/* ── From the docs ── */

export const DOCS_COPY: SectionCopy = {
  id: 'docs',
  eyebrow: 'Docs',
  lead: 'Read the',
  accent: 'docs.',
  body: '',
}

export const DOC_LINKS: readonly { kind: string; title: string; href: string }[] = [
  { kind: 'Guide', title: 'Getting started: your first search in five minutes', href: '/docs/getting-started' },
  { kind: 'Guide', title: 'Self-hosting: run the whole stack with Docker Compose', href: '/docs/self-hosting' },
  { kind: 'Reference', title: 'Providers: every optional key and what it adds', href: '/docs/providers' },
  { kind: 'Reference', title: 'HTTP API: start searches and read the rows', href: '/docs/api' },
]

export const CTA = {
  lead: 'Start with one region',
  accent: 'and one trade.',
}
