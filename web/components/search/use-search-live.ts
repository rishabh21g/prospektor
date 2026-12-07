'use client'

import { useEffect, useReducer, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import { followSearch, type Connection } from '@/lib/client/events'
import { getSearch, searchEventsPath } from '@/lib/client/resources'
import { searchKey, useOrgId } from '@/lib/client/queries/search'
import { creditsKey } from '@/lib/client/queries/session'
import { fetchingArea, isTerminal, liveFromSearch, reduceLive, rowsChanged } from '@/lib/search-events'
import type { Bbox, Search, SearchRegion, SearchStatusEvent } from '@/lib/types/api'

/** The place as the plan stage resolved it: the map can be drawn before the search ends. */
function regionFrom(events: SearchStatusEvent[], radiusKm: number | null): SearchRegion | null {
  const planned = events.find((event) => event.type === 'plan.region')?.data
  if (!planned || typeof planned.lat !== 'number' || typeof planned.lng !== 'number') return null
  // The event carries the box by name ({west, south, east, north}); the Search carries it as four numbers.
  const box = planned.bbox as Partial<Record<'west' | 'south' | 'east' | 'north', unknown>> | null | undefined
  const sides = [box?.west, box?.south, box?.east, box?.north]
  if (!sides.every((side): side is number => typeof side === 'number')) return null
  return { name: String(planned.name ?? ''), lat: planned.lat, lng: planned.lng, bbox: sides as Bbox, radius_km: radiusKm }
}

const HIDDEN_PAUSE_MS = 60_000

/**
 * Follows a running search: one stream while it runs, closed on its end, on unmount, and while
 * the tab has been hidden for a minute. Returns the search as it is now.
 */
export function useSearchLive(initial: Search) {
  const orgId = useOrgId()
  const queryClient = useQueryClient()
  const router = useRouter()
  const [live, dispatch] = useReducer(reduceLive, initial, liveFromSearch)
  const [connection, setConnection] = useState<Connection>('live')
  const [rowsCue, setRowsCue] = useState(0)
  const [status, setStatus] = useState(initial.status)
  const [region, setRegion] = useState(initial.region)
  const [startedAt, setStartedAt] = useState(initial.started_at ?? null)
  const lastProgress = useRef(initial.progress)
  const id = initial.id
  const running = !live.final && !isTerminal(initial.status)

  useEffect(() => {
    if (!running) return
    const finish = (search: Search) => {
      dispatch({ type: 'end', search })
      setStatus(search.status)
      queryClient.setQueryData(searchKey(orgId, id), search)
      // The search, its rows, the history and the balance all changed. Invalidating re-reads the
      // rows once; the row cue is not raised as well, or they would be read twice.
      void queryClient.invalidateQueries({ queryKey: ['leads', orgId] })
      void queryClient.invalidateQueries({ queryKey: ['leads-total', orgId] })
      void queryClient.invalidateQueries({ queryKey: ['searches', orgId] })
      void queryClient.invalidateQueries({ queryKey: creditsKey(orgId) })
    }
    const control = followSearch(
      {
        onBatch(statuses, progress) {
          dispatch({ type: 'batch', statuses, progress })
          const planned = regionFrom(statuses, initial.params.radius_km ?? null)
          if (planned) setRegion(planned)
          const begun = statuses.find((event) => event.type === 'search.started')
          if (begun) setStartedAt((known) => known ?? begun.at)
          const cancelling = statuses.some((event) => event.type === 'search.cancelling')
          // Any stored event means a worker has the search; the snapshot that says so may come later.
          const started = statuses.length > 0 || (progress !== null && progress.stage !== 'queued')
          if (cancelling) setStatus('cancelling')
          else if (started) setStatus((current) => (current === 'queued' ? 'running' : current))
          if (progress && rowsChanged(lastProgress.current, progress)) setRowsCue((n) => n + 1)
          if (progress) lastProgress.current = progress
        },
        onEnd: finish,
        onSnapshot(search) {
          dispatch({ type: 'snapshot', search })
          setStatus(search.status)
          if (search.region) setRegion(search.region)
          if (search.started_at) setStartedAt(search.started_at)
          if (rowsChanged(lastProgress.current, search.progress)) setRowsCue((n) => n + 1)
          lastProgress.current = search.progress
        },
        onConnection: setConnection,
        onUnauthenticated: () => window.location.reload(),
        // Someone deleted it while it was open here: there is nothing left to show.
        onDeleted: () => router.replace('/app/searches'),
      },
      { path: searchEventsPath(id), poll: () => getSearch(id) },
    )

    let hiddenTimer = 0
    const onVisibility = () => {
      window.clearTimeout(hiddenTimer)
      if (document.hidden) hiddenTimer = window.setTimeout(control.pause, HIDDEN_PAUSE_MS)
      else control.resume()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      window.clearTimeout(hiddenTimer)
      control.stop()
    }
    // The radius is fixed when the search is submitted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, orgId, queryClient, running])

  const progress = live.progress ?? initial.progress
  // A worker has the search, but the last snapshot was taken while it was still queued.
  const stale = status !== 'queued' && progress.stage === 'queued'
  const search: Search = live.final ?? {
    ...initial,
    status,
    started_at: startedAt,
    region: region ?? initial.region,
    progress: stale ? { ...progress, stage: 'discovering' } : progress,
    credits: { ...initial.credits, ...(live.credits ?? {}) },
  }
  return { search, events: live.events, fetching: fetchingArea(live.events), connection, rowsCue, running: !live.final && !isTerminal(search.status), markStopping: () => setStatus('cancelling') }
}
