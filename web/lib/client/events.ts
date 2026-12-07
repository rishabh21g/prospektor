/* The event-stream client for a running search (docs/12-lld/web.md §5.6). It owns reconnecting,
   resuming after the last event seen, coalescing bursts into one update, and falling back to
   polling. What the events mean is lib/search-events.ts. */

import { isTerminal } from '@/lib/search-events'
import type { Search, SearchProgressEvent, SearchStatusEvent } from '@/lib/types/api'

export type Connection = 'live' | 'reconnecting' | 'polling'

export interface StreamHandlers {
  /** At most one call per flush interval, however many events arrived. */
  onBatch(statuses: SearchStatusEvent[], progress: SearchProgressEvent | null): void
  onEnd(search: Search): void
  /** A poll's answer, while the stream is down. */
  onSnapshot(search: Search): void
  onConnection(state: Connection): void
  /** The session ended while the stream was open. */
  onUnauthenticated?(): void
  /** The search was deleted while the stream was open: its `end` carries `{id, status: "deleted"}`. */
  onDeleted?(): void
}

/** The part of EventSource this client uses, so tests can stand one in. */
export interface SourceLike {
  addEventListener(type: string, listener: (event: { data?: unknown }) => void): void
  close(): void
}

export interface StreamOptions {
  path: string
  /** Events at or below this `seq` are already known. */
  afterSeq?: number
  open?: (url: string) => SourceLike
  poll: () => Promise<Search>
  flushMs?: number
  pollMs?: number
  /** While polling, how often the stream is tried again. */
  retryStreamMs?: number
  failuresBeforePolling?: number
  /** With the stream open and nothing heard for this long, the search is read once. */
  quietPollMs?: number
}

export interface StreamControl {
  /** Closes the connection and keeps the place; `resume` picks up after the last event seen. */
  pause(): void
  resume(): void
  stop(): void
}

function parse<T>(data: unknown): T | null {
  if (typeof data !== 'string') return null
  try {
    return JSON.parse(data) as T
  } catch {
    return null
  }
}

export function followSearch(handlers: StreamHandlers, options: StreamOptions): StreamControl {
  const { path, poll, flushMs = 400, pollMs = 5_000, retryStreamMs = 30_000, failuresBeforePolling = 3, quietPollMs = 15_000 } = options
  const open = options.open ?? ((url: string) => new EventSource(url) as unknown as SourceLike)

  let lastSeq = options.afterSeq ?? 0
  let source: SourceLike | null = null
  let failures = 0
  let stopped = false
  let paused = false
  let statuses: SearchStatusEvent[] = []
  let progress: SearchProgressEvent | null = null
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let reopenTimer: ReturnType<typeof setTimeout> | null = null
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let quietTimer: ReturnType<typeof setTimeout> | null = null

  function flush() {
    flushTimer = null
    if (statuses.length === 0 && !progress) return
    const batch = statuses
    const snapshot = progress
    statuses = []
    progress = null
    handlers.onBatch(batch, snapshot)
  }

  const scheduleFlush = () => {
    flushTimer ??= setTimeout(flush, flushMs)
  }

  function closeSource() {
    source?.close()
    source = null
  }

  function clearTimers() {
    if (reopenTimer) clearTimeout(reopenTimer)
    if (pollTimer) clearInterval(pollTimer)
    if (quietTimer) clearTimeout(quietTimer)
    reopenTimer = pollTimer = quietTimer = null
  }

  function finish(search: Search) {
    if (flushTimer) clearTimeout(flushTimer)
    flush()
    stopped = true
    closeSource()
    clearTimers()
    handlers.onEnd(search)
  }

  function pollOnce() {
    poll().then(
      (search) => {
        if (stopped || paused) return
        if (isTerminal(search.status)) finish(search)
        else handlers.onSnapshot(search)
      },
      () => {},
    )
  }

  function startPolling() {
    if (pollTimer) return
    handlers.onConnection('polling')
    pollOnce()
    pollTimer = setInterval(pollOnce, pollMs)
  }

  // An open stream can still be silent: a proxy holding frames back, or a search with nothing to
  // say yet. Keep-alive comments never reach script, so silence is answered by reading the search.
  function heard() {
    if (quietTimer) clearTimeout(quietTimer)
    quietTimer = setTimeout(() => {
      quietTimer = null
      if (stopped || paused) return
      if (!pollTimer) pollOnce()
      heard()
    }, quietPollMs)
  }

  function failed() {
    closeSource()
    if (stopped || paused) return
    failures += 1
    if (failures >= failuresBeforePolling) {
      startPolling()
      reopenTimer = setTimeout(connect, retryStreamMs)
      return
    }
    handlers.onConnection('reconnecting')
    reopenTimer = setTimeout(connect, Math.min(8_000, 1_000 * 2 ** (failures - 1)))
  }

  function connect() {
    reopenTimer = null
    if (stopped || paused) return
    closeSource()
    // Resume after the last event seen; the API replays from there and then sends a fresh snapshot.
    const current = open(lastSeq > 0 ? `${path}?after=${lastSeq}` : path)
    source = current
    heard()

    current.addEventListener('open', () => {
      if (source !== current) return
      failures = 0
      if (pollTimer) clearInterval(pollTimer)
      pollTimer = null
      handlers.onConnection('live')
    })
    current.addEventListener('status', (event) => {
      const status = parse<SearchStatusEvent>(event.data)
      // A replay after reconnecting may repeat what was already delivered.
      if (source !== current || !status) return
      heard()
      if (status.seq <= lastSeq) return
      lastSeq = status.seq
      statuses.push(status)
      scheduleFlush()
    })
    current.addEventListener('progress', (event) => {
      const snapshot = parse<SearchProgressEvent>(event.data)
      if (source !== current || !snapshot) return
      heard()
      progress = snapshot
      scheduleFlush()
    })
    current.addEventListener('end', (event) => {
      const search = parse<Search | { id: string; status: 'deleted' }>(event.data)
      if (source !== current || !search) return
      if (search.status === 'deleted') {
        stopped = true
        closeSource()
        clearTimers()
        handlers.onDeleted?.()
        return
      }
      finish(search)
    })
    current.addEventListener('error', (event) => {
      if (source !== current) return
      // The server's own `error` event carries data; a dropped connection carries none.
      const sent = parse<{ code?: string }>(event.data)
      if (sent?.code === 'unauthenticated') {
        stopped = true
        closeSource()
        clearTimers()
        handlers.onUnauthenticated?.()
        return
      }
      failed()
    })
  }

  connect()

  return {
    pause() {
      if (stopped || paused) return
      paused = true
      closeSource()
      clearTimers()
    },
    resume() {
      if (stopped || !paused) return
      paused = false
      failures = 0
      connect()
    },
    stop() {
      stopped = true
      if (flushTimer) clearTimeout(flushTimer)
      closeSource()
      clearTimers()
    },
  }
}
