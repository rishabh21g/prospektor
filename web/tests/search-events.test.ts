import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { followSearch, type Connection, type SourceLike } from '../lib/client/events'
import { EMPTY_LIVE, fetchingArea, liveFromSearch, reduceLive, rowsChanged } from '../lib/search-events'
import { elapsedWords, foundSentence, narrate, searchSentence, stageLine, stateWord, stepOf, told, unreadWebsites } from '../lib/search-story'
import type { Search, SearchProgress, SearchProgressEvent, SearchStatusEvent } from '../lib/types/api'

const status = (seq: number, type = 'stage.progress'): SearchStatusEvent => ({ seq, at: '2026-10-04T09:30:00Z', stage: 'crawling', message: `event ${seq}`, type, data: {} })

const progress = (over: Partial<SearchProgress> = {}): SearchProgress => ({
  stage: 'crawling', message: '', discovered: 240, leads: 212, with_website: 180, with_email: 40, with_phone: 200,
  crawl_total: 180, crawl_done: 38, crawl_cached: 0, verify_total: null, verify_done: null, score_total: null, score_done: null, ...over,
})

const snapshot = (over: Partial<SearchProgress> = {}, claimed = 31): SearchProgressEvent => ({ ...progress(over), credits: { reserved: 50, claimed } })

const search = (over: Partial<Search> = {}): Search => ({
  id: 'srch_1', status: 'running', partial: false, name: null,
  params: { categories: ['dentist'], region: 'Sydney', radius_km: 10, crawl: true },
  created_by: { type: 'user', id: 'usr_1' }, created_at: '2026-10-04T09:30:00Z', started_at: null, finished_at: null,
  region: { name: 'Sydney, New South Wales, Australia', lat: -33.87, lng: 151.21, radius_km: 10, bbox: [0, 0, 0, 0] },
  progress: progress(), summary: null, error: null, error_code: null, suggestions: [], credits: { reserved: 50, claimed: 31, spent: null, breakdown: null },
  ...over,
})

describe('the live reducer', () => {
  it('applies each status event once, however often the stream repeats it', () => {
    let state = reduceLive(EMPTY_LIVE, { type: 'batch', statuses: [status(1), status(2), status(3)], progress: null })
    // A reconnect replays from an older point.
    const replayed = reduceLive(state, { type: 'batch', statuses: [status(2), status(3)], progress: null })
    expect(replayed).toBe(state)
    state = reduceLive(state, { type: 'batch', statuses: [status(3), status(4)], progress: null })
    expect(state.events.map((event) => event.seq)).toEqual([1, 2, 3, 4])
    expect(state.lastSeq).toBe(4)
  })

  it('orders a batch that arrived out of order', () => {
    const state = reduceLive(EMPTY_LIVE, { type: 'batch', statuses: [status(2), status(1)], progress: null })
    expect(state.events.map((event) => event.seq)).toEqual([1, 2])
  })

  it('treats a progress snapshot as the whole truth', () => {
    let state = reduceLive(EMPTY_LIVE, { type: 'batch', statuses: [], progress: snapshot({ with_email: 40 }) })
    state = reduceLive(state, { type: 'batch', statuses: [], progress: snapshot({ with_email: 55, crawl_done: 60 }, 44) })
    expect(state.progress?.with_email).toBe(55)
    expect(state.credits).toEqual({ reserved: 50, claimed: 44 })
    expect(state.progress).not.toHaveProperty('credits')
  })

  it('does not let a late snapshot or poll move a finished search back', () => {
    const done = search({ status: 'done', progress: progress({ stage: 'done', crawl_done: 180, with_email: 163 }) })
    let state = reduceLive(liveFromSearch(search()), { type: 'end', search: done })
    state = reduceLive(state, { type: 'batch', statuses: [status(9)], progress: snapshot({ with_email: 12 }) })
    state = reduceLive(state, { type: 'snapshot', search: search() })
    expect(state.final?.status).toBe('done')
    expect(state.progress?.with_email).toBe(163)
    expect(state.lastSeq).toBe(9)
  })

  it('a poll that finds the search over ends it', () => {
    const state = reduceLive(liveFromSearch(search()), { type: 'snapshot', search: search({ status: 'partial' }) })
    expect(state.final?.status).toBe('partial')
  })

  it('cues a re-read of the rows only when rows changed', () => {
    expect(rowsChanged(progress(), progress({ with_email: 99 }))).toBe(false)
    expect(rowsChanged(progress(), progress({ crawl_done: 39 }))).toBe(true)
    expect(rowsChanged(null, progress())).toBe(true)
    expect(rowsChanged(progress(), null)).toBe(false)
  })
})

class FakeSource implements SourceLike {
  static opened: FakeSource[] = []
  closed = false
  private listeners = new Map<string, ((event: { data?: unknown }) => void)[]>()
  constructor(readonly url: string) {
    FakeSource.opened.push(this)
  }
  addEventListener(type: string, listener: (event: { data?: unknown }) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener])
  }
  close() {
    this.closed = true
  }
  emit(type: string, data?: unknown) {
    for (const listener of this.listeners.get(type) ?? []) listener({ data: data === undefined ? undefined : JSON.stringify(data) })
  }
}

describe('the stream client', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    FakeSource.opened = []
  })
  afterEach(() => vi.useRealTimers())

  function follow(poll = vi.fn<() => Promise<Search>>(() => Promise.resolve(search()))) {
    const batches: { seqs: number[]; progress: SearchProgressEvent | null }[] = []
    const connections: Connection[] = []
    const ended: Search[] = []
    const snapshots: Search[] = []
    const control = followSearch(
      {
        onBatch: (statuses, snap) => batches.push({ seqs: statuses.map((event) => event.seq), progress: snap }),
        onEnd: (final) => ended.push(final),
        onSnapshot: (current) => snapshots.push(current),
        onConnection: (state) => connections.push(state),
      },
      { path: '/api/v2/searches/srch_1/events', open: (url) => new FakeSource(url), poll },
    )
    return { batches, connections, ended, snapshots, control, poll }
  }

  it('stops without an end when the search was deleted under it', () => {
    const deleted = vi.fn()
    const ended = vi.fn()
    followSearch(
      { onBatch: () => {}, onEnd: ended, onSnapshot: () => {}, onConnection: () => {}, onDeleted: deleted },
      { path: '/api/v2/searches/srch_1/events', open: (url) => new FakeSource(url), poll: () => Promise.resolve(search()) },
    )
    FakeSource.opened[0].emit('end', { id: 'srch_1', status: 'deleted' })
    expect(deleted).toHaveBeenCalledOnce()
    expect(ended).not.toHaveBeenCalled()
  })

  it('coalesces a burst into one update with the latest snapshot', () => {
    const { batches } = follow()
    const source = FakeSource.opened[0]
    source.emit('open')
    for (let seq = 1; seq <= 300; seq += 1) source.emit('status', status(seq))
    source.emit('progress', snapshot({ crawl_done: 10 }))
    source.emit('progress', snapshot({ crawl_done: 90 }))
    expect(batches).toHaveLength(0)
    vi.advanceTimersByTime(400)
    expect(batches).toHaveLength(1)
    expect(batches[0].seqs).toHaveLength(300)
    expect(batches[0].progress?.crawl_done).toBe(90)
  })

  it('reconnects after the last event seen and does not deliver a replayed event twice', () => {
    const { batches, connections } = follow()
    const first = FakeSource.opened[0]
    first.emit('open')
    first.emit('status', status(1))
    first.emit('status', status(2))
    vi.advanceTimersByTime(400)
    first.emit('error')
    expect(first.closed).toBe(true)
    expect(connections).toEqual(['live', 'reconnecting'])

    vi.advanceTimersByTime(1_000)
    const second = FakeSource.opened[1]
    expect(second.url).toBe('/api/v2/searches/srch_1/events?after=2')
    second.emit('open')
    // A server that replays too much must not cause duplicates.
    second.emit('status', status(2))
    second.emit('status', status(3))
    vi.advanceTimersByTime(400)
    expect(batches.map((batch) => batch.seqs)).toEqual([[1, 2], [3]])
    expect(connections).toEqual(['live', 'reconnecting', 'live'])
  })

  it('ignores events from a connection it has already replaced', () => {
    const { batches } = follow()
    const first = FakeSource.opened[0]
    first.emit('error')
    vi.advanceTimersByTime(1_000)
    first.emit('status', status(7))
    vi.advanceTimersByTime(400)
    expect(batches).toHaveLength(0)
  })

  it('falls back to polling after three failed reconnects and keeps trying the stream', async () => {
    const { connections, snapshots, poll } = follow()
    FakeSource.opened[0].emit('error')
    vi.advanceTimersByTime(1_000)
    FakeSource.opened[1].emit('error')
    vi.advanceTimersByTime(2_000)
    FakeSource.opened[2].emit('error')
    expect(connections).toEqual(['reconnecting', 'reconnecting', 'polling'])
    await vi.advanceTimersByTimeAsync(0)
    expect(poll).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(poll).toHaveBeenCalledTimes(2)
    expect(snapshots).toHaveLength(2)

    await vi.advanceTimersByTimeAsync(25_000)
    const retried = FakeSource.opened[3]
    expect(retried).toBeDefined()
    retried.emit('open')
    const polls = poll.mock.calls.length
    await vi.advanceTimersByTimeAsync(10_000)
    expect(poll).toHaveBeenCalledTimes(polls)
    expect(connections.at(-1)).toBe('live')
  })

  it('a poll that finds the search over ends the follow', async () => {
    const poll = vi.fn(() => Promise.resolve(search({ status: 'done' })))
    const { ended } = follow(poll)
    for (const wait of [0, 1_000, 2_000]) {
      vi.advanceTimersByTime(wait)
      FakeSource.opened.at(-1)!.emit('error')
    }
    await vi.advanceTimersByTimeAsync(0)
    expect(ended.map((final) => final.status)).toEqual(['done'])
    await vi.advanceTimersByTimeAsync(60_000)
    expect(poll).toHaveBeenCalledTimes(1)
  })

  it('flushes what is buffered before the end, then stops', () => {
    const { batches, ended } = follow()
    const source = FakeSource.opened[0]
    source.emit('status', status(1))
    source.emit('end', search({ status: 'done' }))
    expect(batches.map((batch) => batch.seqs)).toEqual([[1]])
    expect(ended).toHaveLength(1)
    expect(source.closed).toBe(true)
    source.emit('error')
    vi.advanceTimersByTime(60_000)
    expect(FakeSource.opened).toHaveLength(1)
  })

  it('pauses for a hidden tab and resumes after the last event', () => {
    const { control } = follow()
    FakeSource.opened[0].emit('status', status(5))
    control.pause()
    expect(FakeSource.opened[0].closed).toBe(true)
    control.resume()
    expect(FakeSource.opened[1].url).toMatch(/after=5$/)
    control.stop()
    expect(FakeSource.opened[1].closed).toBe(true)
  })
})

describe('the story of a search', () => {
  const words = told(search(), ['Dentist'])

  it('names the search as a sentence', () => {
    expect(words).toEqual({ what: 'dentists', where: 'within 10 km of Sydney', near: 'near Sydney' })
    expect(searchSentence(search(), words)).toBe('Dentists within 10 km of Sydney')
    expect(told(search({ region: { name: 'Greater Sydney, Australia', lat: 0, lng: 0, radius_km: null, bbox: [0, 0, 0, 0] } }), ['Dentist', 'Veterinarian']).where).toBe('in Greater Sydney')
  })

  it('shows only the stages this search runs', () => {
    expect(stageLine({ region: 'x', crawl: false }, 'running', 'find').map((step) => step.label)).toEqual(['Find', 'Done'])
    expect(stageLine({ region: 'x', verify: true, icp: 'clinics' }, 'running', 'check').map((step) => `${step.label}:${step.state}`)).toEqual([
      'Find:done', 'Read websites:done', 'Check emails:current', 'Score:upcoming', 'Done:upcoming',
    ])
  })

  it('treats a stage the search does not show as the next one it does', () => {
    const line = stageLine({ region: 'x' }, 'running', stepOf('verifying'))
    expect(line.map((step) => step.state)).toEqual(['done', 'done', 'current'])
  })

  it('tolerates a stage name it has never heard of', () => {
    expect(stepOf('enriching_registers')).toBe(null)
    expect(narrate('running', progress({ stage: 'enriching_registers', message: 'Looking up company registers...' }), words)).toBe('Looking up company registers...')
  })

  it('says what is happening at each stage', () => {
    expect(narrate('queued', progress({ stage: 'queued' }), words)).toBe('Your search is next in line.')
    expect(narrate('running', progress({ stage: 'discovering' }), words)).toBe('Looking up all the dentists we know of within 10 km of Sydney.')
    expect(narrate('running', progress(), words)).toBe("Reading each business's own website for an email and phone. 38 of 180 so far.")
    expect(narrate('done', progress({ stage: 'done', with_email: 163, with_phone: 209 }), words)).toBe('We found 212 dentists near Sydney. 163 have an email, 209 a phone.')
    expect(foundSentence(words, { leads: 0, with_email: 0, with_phone: 0 })).toBe('We do not know of any dentists within 10 km of Sydney.')
    expect(narrate('failed', progress(), words)).toBe('This search could not run. You were not charged.')
  })

  it('picks the state word', () => {
    expect(stateWord({ status: 'running', error_code: null })).toBe('Searching')
    expect(stateWord({ status: 'done', error_code: null })).toBe('Found')
    expect(stateWord({ status: 'done', error_code: null }, true)).toBe('Sent')
    expect(stateWord({ status: 'partial', error_code: 'cancelled' })).toBe('Stopped')
    expect(stateWord({ status: 'partial', error_code: 'deadline' })).toBe('Needs attention')
    expect(stateWord({ status: 'failed', error_code: 'internal' })).toBe('Needs attention')
  })

  it('counts the websites that could not be read', () => {
    expect(unreadWebsites({ ok: 100, blocked: 20, robots: 10, error: 4 })).toBe('34 websites could not be read (blocked or offline), so those businesses may be missing an email.')
    expect(unreadWebsites({ ok: 3 })).toBe(null)
  })
})

describe('a search that has nothing to show yet', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    FakeSource.opened = []
  })
  afterEach(() => vi.useRealTimers())

  const started = (seq: number, type: string, stage: string | null = null): SearchStatusEvent => ({ ...status(seq, type), stage })

  it('reads the search when an open stream has been silent, and not while events arrive', async () => {
    const poll = vi.fn(() => Promise.resolve(search({ status: 'running' })))
    const snapshots: Search[] = []
    const control = followSearch(
      { onBatch: () => {}, onEnd: () => {}, onSnapshot: (current) => snapshots.push(current), onConnection: () => {} },
      { path: '/api/v2/searches/srch_1/events', open: (url) => new FakeSource(url), poll },
    )
    const source = FakeSource.opened[0]
    source.emit('open')
    await vi.advanceTimersByTimeAsync(10_000)
    source.emit('progress', snapshot())
    await vi.advanceTimersByTimeAsync(10_000)
    expect(poll).not.toHaveBeenCalled()

    await vi.advanceTimersByTimeAsync(5_000)
    expect(poll).toHaveBeenCalledTimes(1)
    expect(snapshots).toHaveLength(1)
    await vi.advanceTimersByTimeAsync(15_000)
    expect(poll).toHaveBeenCalledTimes(2)

    control.stop()
    await vi.advanceTimersByTimeAsync(60_000)
    expect(poll).toHaveBeenCalledTimes(2)
  })

  it('knows the area is being fetched from the download start until the categories follow', () => {
    const begun = [started(1, 'search.started'), started(2, 'plan.region')]
    expect(fetchingArea(begun)).toBe(false)
    const downloading = [...begun, started(3, 'stage.started', 'download')]
    expect(fetchingArea(downloading)).toBe(true)
    expect(fetchingArea([...downloading, started(4, 'plan.categories')])).toBe(false)
    expect(fetchingArea([started(1, 'stage.started', 'crawl')])).toBe(false)
  })

  it('says so, and counts the time without going below zero', () => {
    const words = told(search(), ['Dentist'])
    const finding = progress({ stage: 'discovering' })
    expect(narrate('running', finding, words, true)).toBe("This is the first search here, so we are fetching the area's data. About a minute.")
    expect(narrate('running', finding, words)).toBe('Looking up all the dentists we know of within 10 km of Sydney.')
    expect(narrate('queued', progress({ stage: 'queued' }), words, true)).toBe('Your search is next in line.')
    expect([elapsedWords(0, 7_900), elapsedWords(0, 102_000), elapsedWords(0, 3_800_000), elapsedWords(5_000, 0)]).toEqual(['0:07', '1:42', '1:03:20', '0:00'])
  })
})
