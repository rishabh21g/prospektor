import { describe, expect, it } from 'vitest'
import { costLine, insufficientLine } from '../lib/cost'
import { businesses, countsBySourceName, day, dayAgo, distance, listWords, pathWords, pluralWords, safeHref, shortPlace, sourceName, sourceTag } from '../lib/format'
import type { Estimate } from '../lib/types/api'

const estimate = (over: Partial<Estimate> = {}): Estimate => ({
  region: { name: 'Sydney, New South Wales, Australia', lat: -33.87, lng: 151.21, bbox: [0, 0, 0, 0] },
  categories: [{ id: 'dental_clinic', label: 'Dental clinic' }],
  candidates: { total: 212, by_source: { overture: 212 }, exact: true, points: [] },
  expected_leads: { low: 170, high: 212 },
  cost: { unit: 1, max: 50, breakdown: [{ metric: 'lead', unit_cost: 1 }] },
  provider_calls: [],
  balance: 500,
  affordable_leads: 500,
  warnings: [],
  ...over,
})

const base = { what: 'dentists', where: 'within 10 km of Sydney', limit: 50 as number | null, failed: false, balance: 500, unitCost: 1 }

describe('the cost sentence', () => {
  it('says nothing until what and where are set', () => {
    expect(costLine({ ...base, what: '', estimate: null })).toMatchObject({ kind: 'incomplete', canSubmit: false, lines: [] })
  })

  it('states the maximum before submitting', () => {
    expect(costLine({ ...base, estimate: estimate() })).toEqual({
      kind: 'ready',
      lines: ['About 212 dentists within 10 km of Sydney.', 'You asked for up to 50, so this uses at most 50 of your 500 credits.'],
      max: 50, fitLimit: null, canSubmit: true,
    })
  })

  it('does not claim "you asked for" when the limit is not what caps it', () => {
    const line = costLine({ ...base, limit: null, estimate: estimate({ cost: { unit: 1, max: 212, breakdown: [{ metric: 'lead', unit_cost: 1 }] } }) })
    expect(line.lines[1]).toBe('This uses at most 212 of your 500 credits.')
  })

  it('splits out paid options', () => {
    const line = costLine({ ...base, estimate: estimate({ cost: { unit: 2, max: 100, breakdown: [{ metric: 'lead', unit_cost: 1 }, { metric: 'verified_email', unit_cost: 1 }] } }) })
    expect(line.lines[1]).toBe('You asked for up to 50, so this uses at most 50 for the list, plus up to 50 for email checks, of your 500 credits.')
    const finding = costLine({ ...base, estimate: estimate({ cost: { unit: 3, max: 150, breakdown: [{ metric: 'lead', unit_cost: 1 }, { metric: 'verified_email', unit_cost: 1 }, { metric: 'found_email', unit_cost: 1 }] } }) })
    expect(finding.lines[1]).toContain('plus up to 100 for email checks and finding emails')
  })

  it('offers a search that fits instead of refusing', () => {
    const line = costLine({ ...base, estimate: estimate({ balance: 30, affordable_leads: 30 }) })
    expect(line).toMatchObject({ kind: 'too_costly', fitLimit: 30, canSubmit: false })
    expect(line.lines[1]).toBe('You have 30 credits. Search for up to 30 instead?')
  })

  it('says so when there are no credits at all', () => {
    const line = costLine({ ...base, estimate: estimate({ balance: 0, affordable_leads: 0 }) })
    expect(line).toMatchObject({ kind: 'no_credits', canSubmit: false })
    expect(line.lines[1]).toBe('You have no credits left, which is not enough for this search.')
  })

  it('names an empty result before it is paid for', () => {
    const line = costLine({ ...base, what: 'saunas', where: 'within 2 km of Thirsk', estimate: estimate({ candidates: { total: 0, by_source: {}, exact: false, points: [] } }) })
    expect(line).toMatchObject({ kind: 'none_found', canSubmit: false, lines: ['We do not know of any saunas within 2 km of Thirsk.'] })
  })

  it('states only the cap when the count could not be made', () => {
    const line = costLine({ ...base, estimate: estimate({ candidates: null }) })
    expect(line.lines).toEqual(['Up to 50 dentists within 10 km of Sydney.', 'This uses at most 50 of your 500 credits.'])
  })

  it('keeps the button usable when the estimate failed: the limit is still a hard cap', () => {
    expect(costLine({ ...base, estimate: null, failed: true })).toMatchObject({
      kind: 'unknown', canSubmit: true, lines: ['We could not estimate this search. It will use at most 50 credits.'],
    })
    expect(costLine({ ...base, limit: null, estimate: null, failed: true }).lines[0]).toBe('We could not estimate this search. It will use no more than your 500 credits.')
  })

  it('says there are too few credits when the balance cannot pay for one business, with or without a ceiling', () => {
    const line = costLine({ ...base, limit: null, estimate: estimate({ candidates: null, expected_leads: null, balance: 1, affordable_leads: 0, cost: { unit: 2, max: null, breakdown: [{ metric: 'lead', unit_cost: 1 }, { metric: 'verified_email', unit_cost: 1 }] } }) })
    expect(line).toMatchObject({ kind: 'no_credits', canSubmit: false })
  })

  it('reads an estimate that leaves out what the balance pays for', () => {
    const line = costLine({ ...base, limit: 1000, estimate: estimate({ affordable_leads: undefined, balance: 100, cost: { unit: 1, max: 212, breakdown: [{ metric: 'lead', unit_cost: 1 }] } }) })
    expect(line.kind).toBe('no_credits')
  })

  it('explains a 402 from its details', () => {
    expect(insufficientLine({ balance: 1, needed: 2 })).toBe('Each business in this search costs 2 credits and you have 1.')
    expect(insufficientLine({})).toBe('You do not have enough credits for this search.')
  })
})

describe('formatting', () => {
  it('writes counts, places and distances', () => {
    expect(businesses(1)).toBe('1 business')
    expect(businesses(1469)).toBe('1,469 businesses')
    expect(shortPlace('Austin, Travis County, Texas, United States')).toBe('Austin')
    expect(distance(10)).toBe('10 km')
    expect(distance(10, 'mi')).toBe('6.2 mi')
    expect(listWords(['dentists', 'plumbers', 'electricians'])).toBe('dentists, plumbers and electricians')
  })

  it("says the API's singular labels of many", () => {
    expect(['Dental clinic', 'Hair salon', 'Attorney or law firm', 'Plumbing', 'Orthodontics', 'General dentistry', 'Bakery', 'Coffee shop', 'Church'].map(pluralWords)).toEqual([
      'dental clinics', 'hair salons', 'attorneys or law firms', 'plumbing', 'orthodontics', 'general dentistry', 'bakeries', 'coffee shops', 'churches',
    ])
    expect(pathWords(['health_care', 'outpatient_care_facility', 'dental_clinic'], 'dental_clinic')).toBe('health care, outpatient care facility')
  })

  it('writes dates absolutely and recent ones in words', () => {
    expect(day('2026-10-03T13:32:00Z')).toBe('3 Oct 2026')
    expect(day('not a date')).toBe('')
    const now = new Date('2026-10-04T09:00:00Z')
    expect(dayAgo('2026-10-04T01:00:00Z', now)).toBe('today')
    expect(dayAgo('2026-10-03T23:00:00Z', now)).toBe('yesterday')
    expect(dayAgo('2026-09-30T23:00:00Z', now)).toBe('on 30 Sept 2026')
  })

  it('names sources plainly and shows unknown ones as they are', () => {
    expect(sourceName('site_crawl')).toBe("The business's website")
    expect(sourceTag('site_crawl')).toBe('Website')
    expect(sourceName('new_register')).toBe('new register')
  })

  it('shows the open place datasets under one name and adds their counts together', () => {
    for (const source of ['overture', 'foursquare_os', 'alltheplaces', 'lake']) {
      expect(sourceName(source)).toBe('Places data')
      expect(sourceTag(source)).toBe('Places data')
    }
    expect(sourceName('google_places')).toBe('Your Google Places key')
    expect(countsBySourceName({ overture: 150, site_crawl: 12, foursquare_os: 40 })).toEqual([
      { name: 'Places data', source: 'overture', found: 190 },
      { name: "The business's website", source: 'site_crawl', found: 12 },
    ])
  })

  it('only links to web addresses', () => {
    expect(safeHref('https://www.harbour-dental.example/')).toBe('https://www.harbour-dental.example/')
    expect(safeHref('javascript:alert(1)')).toBe(null)
    expect(safeHref('nonsense')).toBe(null)
  })
})
