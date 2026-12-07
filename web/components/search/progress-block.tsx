'use client'

import { useEffect, useState } from 'react'
import { CaretDown, Check, EnvelopeSimple, Globe, Phone, Storefront } from '@phosphor-icons/react'
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from '@/components/wensity/table'
import { SourceSwatch } from '@/components/leads/source-tag'
import { CARD } from '@/components/shell/states'
import { Card, CardContent, CardHeader } from '@/components/wensity/card'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/wensity/collapsible'
import type { Connection } from '@/lib/client/events'
import { count, countsBySourceName, credits as creditWords } from '@/lib/format'
import { elapsedWords, narrate, partialReason, stageLine, stepOf, unreadWebsites, type Step, type StepKey, type Told } from '@/lib/search-story'
import type { Search, SearchProgress } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { CELL, LIST_BARE, LIST_TABLE } from './list-style'
import { Meter, StatusBadge, type StatusTone } from './search-status'
import { StatPanel } from './stat-panel'

/** How long the search has been waiting or running. It ticks on its own, so nothing around it re-renders. */
function Elapsed({ since, waiting }: { since: string; waiting: boolean }) {
  const [now, setNow] = useState<number | null>(null)
  useEffect(() => {
    const tick = () => setNow(Date.now())
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [])
  if (now === null) return null
  return (
    <span className="font-mono text-xs tabular text-ink-2" data-testid="search-elapsed">
      {waiting ? 'Waiting' : 'Running'} for {elapsedWords(Date.parse(since), now)}
    </span>
  )
}

const fraction = (done?: number | null, total?: number | null) => (typeof done === 'number' && total ? Math.round((done / total) * 100) : undefined)

/** The current stage's own measure, where it has one: websites read, emails checked, businesses scored. */
function stageMeter(key: StepKey, progress: SearchProgress): { percent?: number; label: string } {
  if (key === 'read') {
    const percent = fraction(progress.crawl_done, progress.crawl_total)
    return { percent, label: percent === undefined ? 'Working' : `${count(progress.crawl_done ?? 0)} of ${count(progress.crawl_total ?? 0)} websites read` }
  }
  if (key === 'check') return { percent: fraction(progress.verify_done, progress.verify_total), label: 'Emails checked' }
  if (key === 'score') return { percent: fraction(progress.score_done, progress.score_total), label: 'Businesses scored' }
  return { label: 'Working' }
}

const STAGE_PILL: Record<Step['state'], { word: string; tone: StatusTone }> = {
  done: { word: 'Done', tone: 'muted' },
  current: { word: 'Running', tone: 'running' },
  upcoming: { word: 'Waiting', tone: 'muted' },
}

/** The stages as list rows in a Wensity table: done, the one running (its measure and the product's only looping animation), then the rest. */
function StageList({ search, current }: { search: Search; current: StepKey | null }) {
  const steps = stageLine(search.params, search.status, current)
  return (
    <Table density="comfortable" className={cn(LIST_TABLE, LIST_BARE)}>
      <TableCaption className="sr-only">Stages of the search</TableCaption>
      <TableHeader className="sr-only">
        <TableRow>
          <TableHead>State</TableHead>
          <TableHead>Stage</TableHead>
          <TableHead>Progress</TableHead>
          <TableHead>Status</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {steps.map((step) => {
          const meter = step.state === 'current' ? stageMeter(step.key, search.progress) : null
          const pill = STAGE_PILL[step.state]
          return (
            <TableRow key={step.key} aria-current={step.state === 'current' ? 'step' : undefined} className="border-b-0 hover:bg-transparent [&:last-child>td]:border-b-0">
              <TableCell className={cn(CELL, 'w-8 pr-0')}>
                <span aria-hidden="true" className="grid size-4 place-items-center">
                  {step.state === 'done' ? (
                    <Check className="size-3.5 text-verified" weight="bold" />
                  ) : step.state === 'current' ? (
                    <span className="relative grid size-3.5 place-items-center">
                      <span className="stage-ring absolute size-2 rounded-full bg-flag" />
                      <span className="size-2 rounded-full bg-flag" />
                    </span>
                  ) : (
                    <span className="size-1.5 rounded-full bg-line-strong" />
                  )}
                </span>
              </TableCell>
              <TableCell className={cn(CELL, 'text-[15px]', step.state === 'current' ? 'font-medium text-ink' : step.state === 'done' ? 'text-ink' : 'text-ink-3')}>
                {step.label}
                <span className="sr-only">{step.state === 'done' ? ', done' : step.state === 'current' ? ', in progress' : ', not started'}</span>
                {meter ? <Meter percent={meter.percent} label={meter.label} className="mt-2 w-full sm:hidden" /> : null}
              </TableCell>
              <TableCell className={cn(CELL, 'w-56 max-sm:hidden')}>{meter ? <Meter percent={meter.percent} label={meter.label} /> : null}</TableCell>
              <TableCell className={cn(CELL, 'w-px text-right')}>
                <span aria-hidden="true" className={cn(step.state === 'upcoming' && 'opacity-70')}>
                  <StatusBadge tone={pill.tone}>{pill.word}</StatusBadge>
                </span>
              </TableCell>
            </TableRow>
          )
        })}
      </TableBody>
    </Table>
  )
}

function Details({ search }: { search: Search }) {
  const [open, setOpen] = useState(false)
  const summary = search.summary
  if (!summary) return null
  const crawled = summary.crawl_statuses ?? {}
  const outcomes: [string, string][] = [['ok', 'read'], ['blocked', 'blocked'], ['robots', 'asked not to be read'], ['error', 'did not answer']]
  return (
    <Collapsible open={open} onOpenChange={setOpen} variant="inline">
      <CollapsibleTrigger hideIcon className="-ml-2 min-h-9 w-auto cursor-pointer rounded-full px-2 text-ink-2 hover:text-ink">
        <span className="flex items-center gap-1.5">
          <CaretDown aria-hidden="true" className={cn('size-4 transition-transform duration-[var(--dur-move)]', open && 'rotate-180')} />
          {open ? 'Hide details' : 'Show details'}
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <Card className={cn(CARD, 'mt-3 max-w-[720px]')}>
        <dl className="grid gap-x-8 gap-y-5 p-5 text-ink-2 sm:grid-cols-2">
          <div className="space-y-1">
            <dt className="eyebrow pb-1 text-ink-2">Listings by source</dt>
            {countsBySourceName(summary.by_source ?? {}).map(({ name, source, found }) => (
              <dd key={name} className="flex justify-between gap-3"><span className="flex items-center gap-2"><SourceSwatch source={source} className="size-1.5" />{name}</span><span className="font-mono text-xs tabular">{count(found)}</span></dd>
            ))}
            <dd className="type-hint pt-1">{typeof summary.found === 'number' && typeof summary.after_dedupe === 'number' ? `${count(summary.found)} listings became ${count(summary.after_dedupe)} businesses once duplicates were merged.` : null}</dd>
          </div>
          <div className="space-y-1">
            <dt className="eyebrow pb-1 text-ink-2">Websites</dt>
            {outcomes.filter(([name]) => crawled[name]).map(([name, words]) => (
              <dd key={name} className="flex justify-between gap-3"><span className="first-letter:uppercase">{words}</span><span className="font-mono text-xs tabular">{count(crawled[name])}</span></dd>
            ))}
            {Object.keys(crawled).length === 0 ? <dd>None were read.</dd> : null}
          </div>
          <div className="space-y-1">
            <dt className="eyebrow pb-1 text-ink-2">Credits</dt>
            {(search.credits.breakdown ?? []).map((line) => (
              <dd key={line.metric} className="flex justify-between gap-3"><span>{count(line.units)} × {line.metric.replace(/_/g, ' ')}</span><span className="font-mono text-xs tabular">{count(line.credits)}</span></dd>
            ))}
            <dd className="flex justify-between gap-3 text-ink"><span>Used</span><span className="font-mono text-xs tabular">{creditWords(search.credits.spent ?? 0)}</span></dd>
          </div>
        </dl>
        </Card>
      </CollapsibleContent>
    </Collapsible>
  )
}

interface Props {
  search: Search
  words: Told
  running: boolean
  connection: Connection
  /** The step last known, kept when a stage arrives that this build has no name for. */
  current: StepKey | null
  /** The area's data is being downloaded before the search can look anything up. */
  fetching?: boolean
}

/** While running: the narrator, the stages as a list, and live counts. When finished: one sentence and the details. */
export function ProgressBlock({ search, words, running, connection, current, fetching = false }: Props) {
  const { progress } = search
  const sentence = narrate(search.status, progress, words, fetching)
  const waiting = search.status === 'queued'
  const caution = !running ? [partialReason(search.status === 'partial' ? (search.error_code ?? null) : null), unreadWebsites(search.summary?.crawl_statuses)].filter(Boolean) : []

  return (
    <section aria-label="Progress" className="space-y-5">
      {running ? (
        <Card className={CARD}>
          <CardHeader className="flex-row flex-wrap items-baseline justify-between gap-x-4 gap-y-1 space-y-0 px-5 pb-0 pt-5">
            <h3 className="text-[15px] font-medium text-ink">Live progress</h3>
            <Elapsed since={waiting ? search.created_at : (search.started_at ?? search.created_at)} waiting={waiting} />
          </CardHeader>
          <CardContent className="px-3 pb-2 pt-0">
            <p className="say mt-3 max-w-[40ch] px-2 text-ink" aria-live="polite">{sentence}</p>
            <div className="mt-3">
              <StageList search={search} current={current ?? stepOf(progress.stage)} />
            </div>
          </CardContent>
        </Card>
      ) : (
        <p className="say max-w-[40ch] text-ink" aria-live="polite">{sentence}</p>
      )}
      {running ? (
        <>
          <StatPanel
            live
            label="Found so far"
            stats={[
              { label: 'Businesses', icon: Storefront, value: progress.leads, caption: 'so far', flag: true },
              { label: 'With website', icon: Globe, value: progress.with_website },
              { label: 'With email', icon: EnvelopeSimple, value: progress.with_email },
              { label: 'With phone', icon: Phone, value: progress.with_phone },
            ]}
          />
          <p className="text-ink-2">
            Credits used: <span className="font-mono text-xs tabular text-ink">{count(search.credits.claimed)}</span> of at most <span className="font-mono text-xs tabular">{count(search.credits.reserved)}</span>
            {connection !== 'live' ? <span role="status" className="ml-3 text-ink-3">Reconnecting…</span> : null}
          </p>
          <p className="type-hint text-ink-2">You can leave this page. The search keeps running and will be on your Home.</p>
        </>
      ) : (
        <>
          {caution.map((line) => (
            <p key={line} className="max-w-[640px] border-l-2 border-caution pl-3 text-ink-2">{line}</p>
          ))}
          {search.status === 'failed' ? (
            <p className="max-w-[640px] text-ink-2">{search.error ?? 'Something went wrong on our side.'}</p>
          ) : null}
          <Details search={search} />
        </>
      )}
    </section>
  )
}
