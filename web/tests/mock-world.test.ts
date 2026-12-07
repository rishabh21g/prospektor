import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { leadsQuery, viewFromQuery, viewKey } from '../lib/filters'
import { mergePages } from '../lib/pages'
import * as store from '../lib/mock/store'
import * as world from '../lib/mock/world'
import type { LeadsPage, SearchRequest } from '../lib/types/api'

const body: SearchRequest = { categories: ['dentist'], region: 'Sydney, New South Wales, Australia', radius_km: 10, limit: 50, crawl: true }

function newCaller(): world.Caller {
  const token = store.signup({ email: `t${Math.random().toString(36).slice(2)}@harbour-test.example`, password: 'a-long-enough-password', accept_terms: true })
  return store.caller(token)
}

const query = (text: string) => new URLSearchParams(text)

describe('the mock backend', () => {
  beforeEach(() => vi.useFakeTimers({ now: new Date('2026-10-04T09:30:00Z') }))
  afterEach(() => vi.useRealTimers())

  it('a double submit with one Idempotency-Key starts one search', () => {
    const caller = newCaller()
    const first = world.submit(caller, body, 'key-1')
    const second = world.submit(caller, { ...body }, 'key-1')
    expect(second.id).toBe(first.id)
    expect(world.searches(caller, query('')).data).toHaveLength(1)
    expect(store.balanceOf(caller.orgId)).toBe(450)
    expect(() => world.submit(caller, { ...body, limit: 10 }, 'key-1')).toThrowError(/different request/)
  })

  it('plays a search through queued, discovering, crawling and done, with events numbered once', () => {
    const caller = newCaller()
    const { id } = world.submit(caller, body, null)
    expect(world.search(caller, id).status).toBe('queued')
    expect(() => world.leads(caller, query(''), id)).toThrowError(/not found any businesses yet/)

    vi.advanceTimersByTime(2_000)
    expect(world.search(caller, id).progress.stage).toBe('discovering')

    vi.advanceTimersByTime(3_000)
    const crawling = world.search(caller, id)
    expect(crawling.progress.stage).toBe('crawling')
    expect(crawling.progress.leads).toBe(50)
    const early = world.leads(caller, query('limit=200'), id)
    expect(early.complete).toBe(false)
    expect(early.data.some((lead) => lead.crawl_status === null && lead.website)).toBe(true)

    const first = world.streamTick(caller, id, 0).statuses
    vi.advanceTimersByTime(60_000)
    const all = world.streamTick(caller, id, 0)
    expect(all.end?.status).toBe('done')
    expect(all.statuses.map((event) => event.seq)).toEqual(all.statuses.map((_, index) => index + 1))
    // Events already delivered keep their numbers, so a resumed stream never repeats or skips.
    expect(all.statuses.slice(0, first.length).map((event) => event.type)).toEqual(first.map((event) => event.type))
    expect(world.streamTick(caller, id, first.length).statuses[0].seq).toBe(first.length + 1)
    expect(all.statuses.at(-1)?.type).toBe('search.finished')

    const done = world.search(caller, id)
    expect(done.credits).toMatchObject({ reserved: 0, spent: 50 })
    expect(done.summary?.after_dedupe).toBe(50)
    expect(store.balanceOf(caller.orgId)).toBe(450)
  })

  it('keeps or discards what was found when a search is stopped', () => {
    const caller = newCaller()
    const kept = world.submit(caller, body, null)
    vi.advanceTimersByTime(6_000)
    expect(world.cancel(caller, kept.id, true).status).toBe('cancelling')
    vi.advanceTimersByTime(2_000)
    expect(world.search(caller, kept.id)).toMatchObject({ status: 'partial', error_code: 'cancelled' })
    expect(world.leads(caller, query(''), kept.id).data.length).toBeGreaterThan(0)
    expect(() => world.cancel(caller, kept.id, true)).toThrowError(/already ended/)

    const dropped = world.submit(caller, { ...body, limit: 20 }, null)
    vi.advanceTimersByTime(6_000)
    world.cancel(caller, dropped.id, false)
    vi.advanceTimersByTime(2_000)
    expect(world.search(caller, dropped.id).status).toBe('cancelled')
    // 50 kept and charged; the 20 that were discarded are refunded.
    expect(store.balanceOf(caller.orgId)).toBe(450)
  })

  it('refuses a search the balance cannot pay for, and lowers the limit when it can pay for some', () => {
    const caller = newCaller()
    store.adjustBalance(caller.orgId, -470)
    const quote = world.estimate(caller, body)
    expect(quote).toMatchObject({ balance: 30, affordable_leads: 30 })
    expect(world.submit(caller, body, null).params.limit).toBe(30)
    expect(() => world.submit(caller, body, null)).toThrowError(/Not enough credits/)
  })

  it('names the field when the place or the category is not known', () => {
    const caller = newCaller()
    expect(() => world.estimate(caller, { ...body, region: 'Atlantis' })).toThrow(expect.objectContaining({ code: 'region_not_found', fields: { region: expect.any(String) } }))
    expect(() => world.estimate(caller, { ...body, categories: ['tooth_fairy'] })).toThrow(expect.objectContaining({ code: 'unknown_category' }))
    expect(world.estimate(caller, { ...body, categories: ['sauna'], region: 'Thirsk', radius_km: 2 }).candidates?.total).toBe(0)
  })

  it('pages 1,640 leads by cursor without repeating or losing one, and rejects a cursor from another filter', () => {
    const token = store.login({ email: store.DEMO_EMAIL, password: store.DEMO_PASSWORD })
    const caller = store.caller(token)
    const id = 'srch_01JMOCKSYDNEYDENTISTS'
    const pages: LeadsPage[] = []
    let cursor: string | null | undefined = null
    do {
      const page: LeadsPage = world.leads(caller, query(leadsQuery({ filter: {}, sort: null, limit: 200, cursor }).slice(1)), id)
      pages.push(page)
      cursor = page.next_cursor
    } while (cursor)
    const merged = mergePages(pages)
    expect(merged.rows).toHaveLength(1640)
    expect(new Set(merged.rows.map((lead) => lead.id)).size).toBe(1640)
    expect(merged.rows.every((lead) => lead.sources.length > 0 && lead.phones.concat(lead.emails).every((value) => value.source && value.fetched_at))).toBe(true)

    const counted = world.leads(caller, query('has_email=true&limit=1&include_total=true'), id)
    expect(counted.total).toBeGreaterThan(500)
    expect(counted.total).toBeLessThan(1640)
    expect(() => world.leads(caller, query(`has_email=true&cursor=${pages[0].next_cursor}`), id)).toThrowError(/different filter/)
  })

  it('builds an export from a filter selection and escapes spreadsheet formulas', () => {
    const token = store.login({ email: store.DEMO_EMAIL, password: store.DEMO_PASSWORD })
    const caller = store.caller(token)
    const job = world.createExport(caller, { selection: { filter: { search_id: 'srch_01JMOCKLEEDSTRADES00', has_email: true }, exclude_ids: [] }, format: 'csv' }, 'exp-key')
    expect(job.status).toBe('queued')
    expect(() => world.download(caller, job.id)).toThrowError(/still being prepared/)
    vi.advanceTimersByTime(2_000)
    const ready = world.getExport(caller, job.id)
    expect(ready.status).toBe('done')
    const file = world.download(caller, job.id)
    expect(file.body.split('\r\n')).toHaveLength((ready.row_count ?? 0) + 1)
    expect(file.body.split('\r\n')[1]).not.toContain('"+')
    expect(file.body.split('\r\n')[1]).toContain(`"'+44`)
  })
})

describe('a filter changed quickly', () => {
  it('the answer to the older filter never replaces the newer one', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const release: Record<string, (rows: string[]) => void> = {}
    const aborted: string[] = []
    const keyOf = (text: string) => ['leads', 'org_1', viewKey(viewFromQuery(new URLSearchParams(text)))] as const
    const fetchRows = (text: string) => ({
      queryKey: keyOf(text),
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        new Promise<string[]>((resolve) => {
          signal.addEventListener('abort', () => aborted.push(text))
          release[text] = resolve
        }),
    })

    const observer = new QueryObserver<string[]>(client, fetchRows('has_email=true'))
    const seen: (string[] | undefined)[] = []
    const stop = observer.subscribe((result) => seen.push(result.data))
    // The person changes the filter before the first answer is back.
    observer.setOptions(fetchRows('has_phone=true'))
    await Promise.resolve()

    release['has_phone=true'](['phone-row'])
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual(['phone-row']))
    // The slow, older answer arrives last.
    release['has_email=true'](['email-row'])
    await new Promise((resolve) => setTimeout(resolve, 0))

    expect(observer.getCurrentResult().data).toEqual(['phone-row'])
    expect(seen).not.toContainEqual(['email-row'])
    // And the request for the abandoned filter was cancelled.
    expect(aborted).toEqual(['has_email=true'])
    stop()
  })
})
