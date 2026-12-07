'use client'

import { IconCheck } from '@tabler/icons-react'
import { Progress } from '@/components/wensity/progress'
import type { Job, Stage } from '@/lib/app/api'
import { count } from '@/lib/app/format'
import { cn } from '@/lib/utils'

const LABEL: Record<Stage, string> = {
  queued: 'Queued',
  discovering: 'Finding businesses',
  crawling: 'Reading websites',
  checking_emails: 'Checking email domains',
  verifying: 'Verifying emails',
  scoring: 'Scoring',
  done: 'Done',
  failed: 'Failed',
}

/** The stations this search passes through, given what was asked for. */
function stagesFor(job: Job): Stage[] {
  const { params, progress } = job
  const planned: (Stage | false)[] = [
    'queued',
    'discovering',
    params.crawl && 'crawling',
    params.crawl && 'checking_emails',
    Boolean(params.verify || params.only_verified) && 'verifying',
    Boolean(params.icp) && 'scoring',
    'done',
  ]
  const stages = planned.filter((stage): stage is Stage => Boolean(stage))
  // A stage the server reports but the plan missed still gets a station, in pipeline order.
  if (progress.stage !== 'failed' && !stages.includes(progress.stage)) {
    const order: Stage[] = ['queued', 'discovering', 'crawling', 'checking_emails', 'verifying', 'scoring', 'done']
    stages.push(progress.stage)
    stages.sort((a, b) => order.indexOf(a) - order.indexOf(b))
  }
  return stages
}

function detail(job: Job): string {
  const { progress } = job
  switch (progress.stage) {
    case 'queued':
      return 'Waiting for a free slot on the server.'
    case 'discovering':
      return 'Looking up the region and its businesses. The first search of a region downloads its map data, which takes about a minute.'
    case 'crawling':
      if (progress.crawl_total) {
        const cached = progress.crawl_cached ? `, ${count(progress.crawl_cached)} more already cached` : ''
        return `${count(progress.crawl_done ?? 0)} of ${count(progress.crawl_total)} websites read${cached}.`
      }
      return 'Reading business websites.'
    case 'checking_emails':
      return 'Checking that each email domain accepts mail.'
    case 'verifying':
      return 'Asking the verifier about each address.'
    case 'scoring':
      return 'Scoring each lead against your ideal customer.'
    default:
      return progress.message ?? ''
  }
}

/** The traverse: one line, a station per stage, the gold find marking where the search is now. */
export function StageTrack({ job }: { job: Job }) {
  const stages = stagesFor(job)
  const finished = job.status === 'done'
  const at = finished ? stages.length - 1 : Math.max(0, stages.indexOf(job.progress.stage))
  const { progress } = job
  // The server reports the crawl in steps, so the bar stays indeterminate until the first one lands.
  const crawling = progress.stage === 'crawling' && Boolean(progress.crawl_total) && Boolean(progress.crawl_done)

  return (
    <div>
      <ol className="flex" aria-label="Progress through the stages">
        {stages.map((stage, index) => {
          const state = finished || index < at ? 'past' : index === at ? 'now' : 'ahead'
          return (
            <li
              key={stage}
              aria-current={state === 'now' ? 'step' : undefined}
              className="relative flex min-w-0 flex-1 flex-col items-center"
            >
              {/* The line to the previous station. */}
              {index > 0 ? (
                <span
                  aria-hidden="true"
                  className={cn(
                    'absolute left-[-50%] right-1/2 top-[9px] h-px',
                    state === 'ahead' ? 'border-t border-dashed border-[var(--border-strong)]' : 'bg-primary',
                  )}
                />
              ) : null}
              <span
                className={cn(
                  'relative z-[1] grid size-[19px] place-items-center rounded-full border',
                  state === 'past' && 'border-primary bg-primary text-primary-foreground',
                  state === 'now' && 'border-strike-ink/30 bg-strike text-strike-ink',
                  state === 'ahead' && 'border-line bg-surface-0',
                )}
              >
                {state === 'past' ? <IconCheck aria-hidden="true" className="size-3" stroke={3} /> : null}
                {state === 'now' ? (
                  <>
                    <span aria-hidden="true" className="size-1.5 rounded-full bg-strike-ink" />
                    <svg aria-hidden="true" viewBox="0 0 32 32" className="absolute -inset-[7px] size-[33px] text-primary-text">
                      <circle cx="16" cy="16" r="14.5" fill="none" stroke="currentColor" strokeWidth="1.2" className="radius-line" />
                    </svg>
                  </>
                ) : null}
              </span>
              <span
                className={cn(
                  'mt-2.5 hidden max-w-full truncate px-1 text-center text-[12px] sm:block',
                  state === 'now' ? 'font-medium text-text-0' : state === 'past' ? 'text-text-1' : 'text-text-2',
                )}
              >
                {LABEL[stage]}
                <span className="sr-only">{state === 'past' ? ' (finished)' : state === 'now' ? ' (in progress)' : ' (not started)'}</span>
              </span>
            </li>
          )
        })}
      </ol>

      {!finished ? (
        <div className="mt-4 sm:mt-5">
          <p className="mb-2 text-sm text-text-0 sm:hidden">
            <span className="text-text-1">
              Step {at + 1} of {stages.length}:
            </span>{' '}
            <span className="font-medium">{LABEL[stages[at]]}</span>
          </p>
          <Progress
            size="sm"
            label={LABEL[stages[at]]}
            indeterminate={!crawling}
            value={crawling ? (progress.crawl_done ?? 0) : 0}
            max={crawling ? (progress.crawl_total ?? 1) : 100}
          />
          <p className="mt-2 text-[13px] leading-relaxed text-text-1" data-testid="stage-detail">
            {detail(job)}
          </p>
        </div>
      ) : null}
    </div>
  )
}
