'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { IconArrowLeft } from '@tabler/icons-react'
import { Alert } from '@/components/wensity/alert'
import { Button } from '@/components/wensity/button'
import { Skeleton } from '@/components/wensity/skeleton'
import { ApiError, isAbort, isActive, requestFrom, suggestionsIn, type Job, type StatusEvent } from '@/lib/app/api'
import { clock, count, credits, dateTime, duration, searchTitle } from '@/lib/app/format'
import { cn } from '@/lib/utils'
import { ErrorPanel, Panel, PanelTitle, StatusBadge } from './bits'
import { Results } from './results'
import { prefillSearch } from './search-form'
import { useApp } from './session'
import { StageTrack } from './stage-track'

const wait = (ms: number, signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    const timer = setTimeout(resolve, ms)
    signal.addEventListener('abort', () => {
      clearTimeout(timer)
      resolve()
    })
  })

/** The job, kept current: the event stream for messages, a slow poll for the counts in between. */
function useLiveJob(id: string) {
  const { api, refreshMe } = useApp()
  const [job, setJob] = useState<Job | null>(null)
  const [events, setEvents] = useState<StatusEvent[]>([])
  const [error, setError] = useState<ApiError | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    let lastSeq = 0
    let ended = false

    const fail = (caught: unknown) => {
      if (signal.aborted || isAbort(caught)) return
      setError(caught instanceof ApiError ? caught : new ApiError(0, 'The search could not be loaded.'))
    }

    const onStatus = (event: StatusEvent) => {
      lastSeq = Math.max(lastSeq, event.seq)
      setEvents((current) => (event.seq > (current.at(-1)?.seq ?? 0) ? [...current, event] : current))
    }

    async function poll() {
      while (!signal.aborted && !ended) {
        await wait(2000, signal)
        if (signal.aborted || ended) return
        try {
          const next = await api.search(id, signal)
          if (!ended && !signal.aborted) setJob(next)
        } catch {
          // The stream reports real failures; a missed poll just means older counts.
        }
      }
    }

    async function follow(wasActive: boolean) {
      let failures = 0
      while (!signal.aborted) {
        try {
          const final = await api.follow(id, lastSeq, onStatus, signal)
          if (signal.aborted) return
          if (final) {
            ended = true
            setJob(final)
            // The search just settled: the balance in the header has moved.
            if (wasActive) refreshMe()
            return
          }
          failures = 0
        } catch (caught) {
          if (signal.aborted || isAbort(caught)) return
          failures += 1
          const fatal = caught instanceof ApiError && (caught.status === 401 || caught.status === 404)
          if (fatal || failures > 5) return fail(caught)
        }
        await wait(1500, signal) // dropped before "end": ask again from the last message seen
      }
    }

    api.search(id, signal).then((first) => {
      if (signal.aborted) return
      setJob(first)
      setError(null)
      const active = isActive(first)
      void follow(active)
      if (active) void poll()
    }, fail)

    return () => controller.abort()
  }, [api, id, attempt, refreshMe])

  return { job, events, error, retry: () => setAttempt((value) => value + 1) }
}

function Elapsed({ job }: { job: Job }) {
  const [now, setNow] = useState(() => new Date().toISOString())
  const running = isActive(job)
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => setNow(new Date().toISOString()), 1000)
    return () => clearInterval(timer)
  }, [running])
  const from = job.started_at ?? job.created_at
  return <>{duration(from, job.finished_at ?? now)}</>
}

function Log({ events, live }: { events: StatusEvent[]; live: boolean }) {
  const box = useRef<HTMLOListElement>(null)
  useEffect(() => {
    const element = box.current
    if (element) element.scrollTop = element.scrollHeight
  }, [events.length])

  return (
    <Panel className="flex min-h-0 flex-col">
      <div className="flex items-center justify-between border-b border-line px-4 py-2.5">
        <PanelTitle>Status messages</PanelTitle>
        <span className="readout text-[12px] text-text-2">{events.length}</span>
      </div>
      {events.length === 0 ? (
        <p className="px-4 py-4 text-[13px] text-text-1">{live ? 'Waiting for the first message.' : 'This search left no messages.'}</p>
      ) : (
        <ol ref={box} role="log" aria-live="polite" aria-label="Status messages" data-testid="log" className="max-h-56 overflow-y-auto px-4 py-3 lg:max-h-64">
          {events.map((event) => (
            <li key={event.seq} className="readout flex gap-3 py-0.5 text-[12.5px] leading-relaxed">
              <time dateTime={event.at} className="shrink-0 text-text-2">
                {clock(event.at)}
              </time>
              <span className="min-w-0 break-words text-text-0">{event.message}</span>
            </li>
          ))}
        </ol>
      )}
    </Panel>
  )
}

function Cell({ label, value, note, testId }: { label: string; value: React.ReactNode; note?: React.ReactNode; testId?: string }) {
  return (
    <div className="bg-card px-4 py-3">
      <dt className="text-[12px] text-text-1">{label}</dt>
      <dd className="readout mt-1 text-lg font-medium leading-none text-text-0" data-testid={testId}>
        {value}
      </dd>
      {note ? <dd className="mt-1.5 text-[12px] leading-snug text-text-1">{note}</dd> : null}
    </div>
  )
}

const PENDING = <span className="text-text-2">pending</span>

/** What a status message already tells us before the summary exists. */
function fromMessages(events: StatusEvent[], prefix: string): string | null {
  const found = events.find((event) => event.message.startsWith(prefix))
  return found ? found.message.slice(prefix.length).trim() : null
}

function Counts({ job, events }: { job: Job; events: StatusEvent[] }) {
  const { summary, progress, params } = job
  const region = summary?.region ?? fromMessages(events, 'Region:')
  const categories = summary?.categories.join(', ') ?? fromMessages(events, 'Categories:')
  const crawled = params.crawl
  const fromSites = (after: number, before: number) => (crawled && after - before > 0 ? `${count(after - before)} added by reading websites` : undefined)
  const outcomes = summary ? Object.entries(summary.crawl_statuses) : []
  const checked = (summary?.verified ?? 0) + (summary?.verified_cached ?? 0)

  return (
    <div className="space-y-3">
      <dl className="grid gap-x-8 gap-y-1.5 text-[13px] sm:grid-cols-2">
        <div className="flex gap-2">
          <dt className="shrink-0 text-text-1">Region matched</dt>
          <dd className="min-w-0 text-text-0" data-testid="region">
            {region ?? PENDING}
          </dd>
        </div>
        <div className="flex gap-2">
          <dt className="shrink-0 text-text-1">Categories matched</dt>
          <dd className="readout min-w-0 break-words text-text-0">{categories ?? PENDING}</dd>
        </div>
      </dl>

      <dl className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-3 lg:grid-cols-6">
        <Cell label="Records matched" value={summary ? count(summary.found) : PENDING} note={summary ? 'before removing duplicates' : undefined} />
        <Cell
          label="Leads kept"
          testId="leads-kept"
          value={summary ? count(summary.after_dedupe) : PENDING}
          note={params.limit ? `limit ${count(params.limit)}` : undefined}
        />
        <Cell
          label="With website"
          value={summary ? count(summary.with_website) : PENDING}
          note={
            crawled && progress.crawl_total !== null
              ? `${count(progress.crawl_done ?? 0)} of ${count(progress.crawl_total)} read${progress.crawl_cached ? `, ${count(progress.crawl_cached)} cached` : ''}`
              : !crawled
                ? 'websites not read'
                : undefined
          }
        />
        <Cell label="With phone" value={summary ? count(summary.with_phone) : PENDING} note={summary ? fromSites(summary.with_phone, summary.phones_before_crawl) : undefined} />
        <Cell label="With email" value={summary ? count(summary.with_email) : PENDING} note={summary ? fromSites(summary.with_email, summary.emails_before_crawl) : undefined} />
        <Cell
          label="Credits"
          testId="credits"
          value={job.spent !== null ? `${count(job.spent)} spent` : `${count(job.reserved)} reserved`}
          note={job.spent !== null ? `${count(job.reserved)} were reserved` : 'charged when the search ends'}
        />
      </dl>

      {summary && (outcomes.length || params.icp || params.verify || params.only_verified) ? (
        <ul className="flex flex-wrap gap-x-6 gap-y-1 text-[12.5px] text-text-1">
          {outcomes.length ? (
            <li>
              Websites: <span className="text-text-0">{outcomes.map(([status, total]) => `${count(total)} ${OUTCOME[status] ?? status}`).join(', ')}</span>
            </li>
          ) : null}
          {params.icp ? (
            <li>
              Scoring:{' '}
              <span className="text-text-0">
                {count(summary.scored)} scored, {count(summary.openers)} openers drafted
                {summary.ai_failed ? `, ${count(summary.ai_failed)} AI calls failed` : ''}
              </span>
            </li>
          ) : null}
          {params.verify || params.only_verified ? (
            <li>
              Verification:{' '}
              <span className="text-text-0">
                {count(checked)} addresses checked{summary.verified_cached ? ` (${count(summary.verified_cached)} from cache)` : ''}
                {summary.verify_failed ? `, ${count(summary.verify_failed)} got no answer` : ''}
              </span>
            </li>
          ) : null}
        </ul>
      ) : null}
    </div>
  )
}

const OUTCOME: Record<string, string> = { ok: 'read', blocked: 'blocked', robots: 'closed to crawlers', error: 'failed' }

function Settings({ job }: { job: Job }) {
  const { params } = job
  const items = [
    params.crawl ? 'websites read' : 'dataset only',
    params.include_personal ? 'personal emails kept' : null,
    params.verify || params.only_verified ? (params.only_verified ? 'only verified emails' : 'emails verified') : null,
    params.icp ? 'scored against ideal customer' : null,
  ].filter(Boolean)
  const text = items.join(', ')
  return <>{text.charAt(0).toUpperCase() + text.slice(1)}</>
}

function Failure({ job }: { job: Job }) {
  const { api, refreshMe } = useApp()
  const router = useRouter()
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const suggestions = suggestionsIn(job.error)
  const partial = job.summary !== null

  async function runWith(category: string) {
    setBusy(category)
    setError(null)
    try {
      const next = await api.startSearch(requestFrom(job.params, category))
      refreshMe()
      router.push(`/app/searches/${next.id}`)
    } catch (caught) {
      setError(caught instanceof ApiError ? caught : new ApiError(0, 'The search could not be started.'))
      setBusy(null)
    }
  }

  return (
    <div className="space-y-3">
      <Alert
        variant="error"
        className="shadow-none"
        title={partial ? 'Scoring failed, but the leads were kept' : 'This search failed'}
        data-testid="job-error"
      >
        <p className="text-[13px] leading-relaxed text-text-0">{job.error ?? 'The server gave no reason.'}</p>
        <p className="mt-1 text-[12.5px] leading-relaxed text-text-1">
          {partial ? 'The leads below are unscored and were charged as leads only.' : 'Nothing was charged: the reserved credits were returned.'}
        </p>
        <div className="mt-3 flex flex-wrap items-center gap-2 empty:hidden">
          {suggestions.map((name) => (
            <Button key={name} variant="outline" size="sm" loading={busy === name} disabled={busy !== null && busy !== name} onClick={() => void runWith(name)}>
              Search <span className="readout">{name}</span> instead
            </Button>
          ))}
          {!suggestions.length && !partial && job.error?.startsWith('Interrupted') ? (
            <Button variant="outline" size="sm" loading={busy === job.params.category} onClick={() => void runWith(job.params.category)}>
              Run it again
            </Button>
          ) : null}
        </div>
      </Alert>
      {error ? <ErrorPanel error={error} title={error.status === 402 ? 'Not enough credits' : 'The search could not be started'} /> : null}
    </div>
  )
}

export function SearchView({ id }: { id: string }) {
  const { job, events, error, retry } = useLiveJob(id)
  const router = useRouter()

  const back = (
    <Link href="/app/searches" className="mb-4 inline-flex items-center gap-1.5 rounded-sm text-[13px] text-text-1 hover:text-text-0">
      <IconArrowLeft aria-hidden="true" className="size-3.5" />
      All searches
    </Link>
  )

  if (error && !job) {
    return (
      <>
        {back}
        <ErrorPanel
          error={error}
          title={error.status === 404 ? 'No such search' : undefined}
          onRetry={error.status === 404 ? undefined : retry}
          className="max-w-2xl"
        />
        {error.status === 404 ? (
          <p className="mt-3 text-[13px] text-text-1">It may belong to another organisation, or the address may be mistyped.</p>
        ) : null}
      </>
    )
  }

  if (!job) {
    return (
      <div aria-busy="true" aria-label="Loading the search">
        {back}
        <Skeleton className="h-8 w-72 max-w-full" />
        <Skeleton className="mt-5 h-28 w-full rounded-lg" />
        <Skeleton className="mt-4 h-24 w-full rounded-lg" />
      </div>
    )
  }

  const active = isActive(job)

  return (
    <>
      {back}
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3 pb-5">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <h1 className="heading min-w-0 break-words text-2xl font-semibold text-text-0 sm:text-[1.75rem]">{searchTitle(job)}</h1>
            <span data-testid="job-status" data-status={job.status}>
              <StatusBadge status={job.status} />
            </span>
          </div>
          <p className="mt-1.5 text-[13px] leading-relaxed text-text-1">
            Started {dateTime(job.started_at ?? job.created_at)}, {active ? 'running for' : 'took'} <Elapsed job={job} />. <Settings job={job} />.{' '}
            <span className="readout text-text-2">{job.id}</span>
          </p>
        </div>
        {!active ? (
          <Button
            variant="outline"
            size="md"
            onClick={() => {
              prefillSearch(job.params)
              router.push('/app')
            }}
          >
            {job.status === 'failed' ? 'Edit the search' : 'Search again'}
          </Button>
        ) : null}
      </div>

      {error ? <ErrorPanel error={error} title="Live updates stopped" onRetry={retry} className="mb-4" /> : null}

      {job.status === 'failed' ? (
        <div className="mb-5">
          <Failure job={job} />
        </div>
      ) : null}

      <div className={cn('grid gap-4', 'lg:grid-cols-[minmax(0,1fr)_24rem]')}>
        <div className="min-w-0 space-y-4">
          {job.status !== 'failed' ? (
            <Panel className="px-4 py-5 sm:px-5">
              <StageTrack job={job} />
            </Panel>
          ) : null}
          {job.status !== 'failed' || job.summary ? <Counts job={job} events={events} /> : null}
          {job.status === 'failed' && !job.summary ? (
            <p className="text-[13px] text-text-1">
              Credits: {credits(job.reserved)} reserved, {credits(job.spent ?? 0)} spent.
            </p>
          ) : null}
        </div>
        <Log events={events} live={active} />
      </div>

      {job.summary ? <Results job={job} /> : null}
    </>
  )
}
