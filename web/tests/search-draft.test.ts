import { describe, expect, it } from 'vitest'
import { circleBounds, circleRing, clampRadius, destination, haversineKm, parseLatLng } from '../lib/geo'
import { broaden, draftFromQuery, draftFromSearch, draftToQuery, draftToRequest, EMPTY_DRAFT, isComplete, optionsSummary, STARTER_SEARCHES, starterDraft, widerRadius } from '../lib/search-draft'

const sydney = { ...EMPTY_DRAFT, categories: ['dentist'], place: 'Sydney, New South Wales, Australia', lat: -33.8688, lng: 151.2093 }

describe('the draft search in the URL', () => {
  it('an empty form has a clean address', () => {
    expect(draftToQuery(EMPTY_DRAFT).toString()).toBe('')
    expect(draftFromQuery(new URLSearchParams())).toEqual(EMPTY_DRAFT)
  })

  it('round-trips everything the form holds', () => {
    const draft = { ...sydney, radiusKm: 14, limit: null, crawl: false, includePersonal: true, verify: true, onlyVerified: true, findEmails: true, enrichers: ['apollo'], minConfidence: 0.8, moved: true }
    expect(draftFromQuery(draftToQuery(draft))).toEqual(draft)
  })

  it('drops a place without usable coordinates and clamps the radius', () => {
    const draft = draftFromQuery(new URLSearchParams('c=dentist,dentist,a,b,c,d,e&place=Sydney&at=999,1&r=5000&n=-3'))
    expect(draft.place).toBe('')
    expect(draft.categories).toEqual(['dentist', 'a', 'b', 'c', 'd'])
    expect(draft.radiusKm).toBe(100)
    expect(draft.limit).toBe(50)
  })

  it('carries the description from the website step, and sends only what is filled', () => {
    const draft = { ...sydney, icp: 'Clinics with\nfive chairs', offer: 'Fewer no-shows', tone: '' }
    expect(draftFromQuery(draftToQuery(draft))).toEqual(draft)
    const request = draftToRequest(draft)!
    expect(request.icp).toBe('Clinics with\nfive chairs')
    expect(request.offer).toBe('Fewer no-shows')
    expect('tone' in request).toBe(false)
    expect(draftFromQuery(new URLSearchParams(`tone=${'x'.repeat(300)}`)).tone).toHaveLength(200)
  })

  it('is not sent until what and where are both set', () => {
    expect(draftToRequest({ ...sydney, categories: [] })).toBe(null)
    expect(isComplete(sydney)).toBe(true)
  })

  it('sends the place by name, or by coordinates once the centre was moved', () => {
    expect(draftToRequest(sydney)).toEqual({
      categories: ['dentist'], region: 'Sydney, New South Wales, Australia', radius_km: 10, limit: 50,
      crawl: true, include_personal: false, verify: false, only_verified: false, find_emails: false,
    })
    expect(draftToRequest({ ...sydney, moved: true, lat: -33.9, lng: 151.1 })?.region).toBe('-33.9,151.1')
    expect(draftToRequest({ ...sydney, wholeArea: true })?.radius_km).toBe(null)
  })

  it('never turns a paid option on by itself', () => {
    const request = draftToRequest(draftFromQuery(new URLSearchParams('c=dentist&place=Sydney&at=-33.8,151.2')))
    expect(request).toMatchObject({ verify: false, only_verified: false, find_emails: false })
    expect(request).not.toHaveProperty('sources')
  })

  it('names Google Places only when the search switches it on, with its cap', () => {
    expect(draftToRequest(sydney)).not.toHaveProperty('sources')
    expect(draftToRequest({ ...sydney, google: true })).toMatchObject({ sources: ['google_places'] })
    expect(draftToRequest({ ...sydney, google: true })).not.toHaveProperty('source_budgets')
    expect(draftToRequest({ ...sydney, google: true, googleCalls: 5 })).toMatchObject({ source_budgets: { google_places: { max_calls: 5 } } })
    const draft = { ...sydney, google: true, googleCalls: 5 }
    expect(draftFromQuery(draftToQuery(draft))).toEqual(draft)
    expect(draftFromSearch({ categories: ['plumber'], region: 'Leeds', sources: ['google_places'], source_budgets: { google_places: { max_calls: 7 } } }, null)).toMatchObject({ google: true, googleCalls: 7 })
    expect(optionsSummary({ ...EMPTY_DRAFT, google: true })).toEqual(['Google Places on'])
  })

  it('asks the email waterfall only when switched on, and names the own-key enrichers with a cap', () => {
    expect(draftToRequest({ ...sydney, findEmails: true })).toMatchObject({ find_emails: true })
    const both = draftToRequest({ ...sydney, google: true, googleCalls: 5, enrichers: ['apollo'] }, { apollo: 100 })
    expect(both).toMatchObject({ sources: ['google_places', 'apollo'], source_budgets: { google_places: { max_calls: 5 }, apollo: { max_calls: 100 } } })
    expect(draftToRequest({ ...sydney, enrichers: ['prospeo'] })).toMatchObject({ sources: ['prospeo'] })
    expect(draftToRequest({ ...sydney, enrichers: ['prospeo'] })).not.toHaveProperty('source_budgets')
    expect(draftFromQuery(new URLSearchParams('e=apollo,unknown,apollo')).enrichers).toEqual(['apollo'])
    expect(draftFromSearch({ categories: ['plumber'], region: 'Leeds', find_emails: true, sources: ['google_places', 'apollo'] }, null)).toMatchObject({ findEmails: true, enrichers: ['apollo'], google: true })
    expect(optionsSummary({ ...EMPTY_DRAFT, findEmails: true, enrichers: ['apollo'] })).toEqual(['missing emails found', 'one enricher on your key'])
  })

  it('fills the form from a past search', () => {
    const draft = draftFromSearch({ categories: ['plumber'], region: 'Leeds', radius_km: 8, limit: 200, crawl: true, verify: true }, { name: 'Leeds, England', lat: 53.8, lng: -1.55, radius_km: 8, bbox: [0, 0, 0, 0] })
    expect(draft).toMatchObject({ categories: ['plumber'], place: 'Leeds, England', radiusKm: 8, limit: 200, verify: true, wholeArea: false })
  })

  it('summarises what is not default', () => {
    expect(optionsSummary(EMPTY_DRAFT)).toEqual([])
    expect(optionsSummary({ ...EMPTY_DRAFT, verify: true, crawl: false })).toEqual(['websites not read', 'verification on'])
  })
})

describe('geo', () => {
  it('measures and projects consistently', () => {
    const centre: [number, number] = [151.2093, -33.8688]
    const east = destination(centre, 10, 90)
    expect(haversineKm(centre, east)).toBeCloseTo(10, 3)
    const ring = circleRing(centre, 10)
    expect(ring).toHaveLength(65)
    expect(ring[0]).toEqual(ring[64])
    for (const point of ring) expect(haversineKm(centre, point)).toBeCloseTo(10, 3)
    const [west, south, right, north] = circleBounds(centre, 10)
    expect(west).toBeLessThan(centre[0])
    expect(right).toBeGreaterThan(centre[0])
    expect(south).toBeLessThan(centre[1])
    expect(north).toBeGreaterThan(centre[1])
  })

  it('keeps the radius inside 1 to 100 km', () => {
    expect(clampRadius(0.2)).toBe(1)
    expect(clampRadius(14.4)).toBe(14)
    expect(clampRadius(400)).toBe(100)
  })

  it('reads typed coordinates', () => {
    expect(parseLatLng('-33.87, 151.21')).toEqual({ lat: -33.87, lng: 151.21 })
    expect(parseLatLng('91, 0')).toBe(null)
    expect(parseLatLng('Sydney')).toBe(null)
  })
})

describe('the first search', () => {
  it('a starter fills what and where and leaves every default, so nothing paid is on', () => {
    const draft = starterDraft('dental_clinic', { name: 'Austin, Texas, United States', lat: 30.27, lng: -97.74 })
    expect(draft).toEqual({ ...EMPTY_DRAFT, categories: ['dental_clinic'], place: 'Austin, Texas, United States', lat: 30.27, lng: -97.74 })
    expect(draftToRequest(draft)).toMatchObject({ radius_km: 10, limit: 50, verify: false })
    expect(draftFromQuery(draftToQuery(draft))).toEqual(draft)
  })

  it('every starter names a town or city, never a whole state', () => {
    expect(STARTER_SEARCHES.length).toBeGreaterThan(0)
    expect(new Set(STARTER_SEARCHES.map((starter) => starter.id)).size).toBe(STARTER_SEARCHES.length)
    for (const starter of STARTER_SEARCHES) {
      expect(starter.place).toContain(',')
      expect(starter.says).toContain(` in ${starter.place.split(',')[0]}`)
    }
  })

  it('widens a radius a step at a time, and stops at the widest', () => {
    expect(widerRadius(2)).toBe(10)
    expect(widerRadius(10)).toBe(25)
    expect(widerRadius(60)).toBe(100)
    expect(widerRadius(100)).toBe(null)
  })

  const known = new Map([
    ['professional_service', { parent_id: null }],
    ['legal_service', { parent_id: 'professional_service' }],
    ['attorney_or_law_firm', { parent_id: 'legal_service' }],
    ['civil_rights_lawyer', { parent_id: 'attorney_or_law_firm' }],
    ['patent_law', { parent_id: 'attorney_or_law_firm' }],
  ])

  it('offers the kind of business one level up, once for niche kinds that share it', () => {
    expect(broaden(['civil_rights_lawyer', 'patent_law'], known)).toEqual(['attorney_or_law_firm'])
    expect(broaden(['attorney_or_law_firm'], known)).toEqual(['legal_service'])
  })

  it('does not offer a top-level group, or anything while the parents are unknown', () => {
    expect(broaden(['legal_service'], known)).toBe(null)
    expect(broaden(['civil_rights_lawyer'], new Map([['civil_rights_lawyer', { parent_id: 'attorney_or_law_firm' }]]))).toBe(null)
    expect(broaden(['unknown'], known)).toBe(null)
  })

  it('drops a kind already covered by a broader one', () => {
    expect(broaden(['patent_law', 'legal_service'], known)).toEqual(['legal_service'])
  })
})
