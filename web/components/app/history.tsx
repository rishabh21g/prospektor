'use client'

import Link from 'next/link'
import { IconRefresh } from '@tabler/icons-react'
import { Button } from '@/components/wensity/button'
import { EmptyState } from '@/components/wensity/empty-state'
import { Skeleton } from '@/components/wensity/skeleton'
import { buttonVariants } from '@/components/wensity/button'
import { isActive, type Job } from '@/lib/app/api'
import { count, dateTime, searchTitle } from '@/lib/app/format'
import { useResource } from '@/lib/app/use-resource'
import { cn } from '@/lib/utils'
import { ACCENT, ErrorPanel, PageHead, Panel, StatusBadge } from './bits'
import { useApp } from './session'

const STAGE: Record<string, string> = {
  queued: 'waiting for a slot',
  discovering: 'finding businesses',
  crawling: 'reading websites',
  checking_emails: 'checking email domains',
  verifying: 'verifying emails',
  scoring: 'scoring',
}

function Outcome({ job }: { job: Job }) {
  if (job.summary) {
    const { after_dedupe, with_email, with_phone } = job.summary
    return (
      <span className="readout text-[12.5px] text-text-0">
        {count(after_dedupe)} leads<span className="text-text-1">, {count(with_email)} with email, {count(with_phone)} with phone</span>
      </span>
    )
  }
  if (job.status === 'failed') return <span className="line-clamp-2 text-[12.5px] text-text-1">{job.error}</span>
  if (isActive(job)) {
    const { stage, crawl_done, crawl_total } = job.progress
    return (
      <span className="text-[12.5px] text-text-1">
        {STAGE[stage] ?? stage}
        {stage === 'crawling' && crawl_total ? ` (${count(crawl_done ?? 0)} of ${count(crawl_total)})` : ''}
      </span>
    )
  }
  return null
}

export function History() {
  const { api } = useApp()
  const searches = useResource<Job[]>('searches', (signal) => api.searches(100, signal))
  const jobs = searches.data ?? searches.previous

  return (
    <>
      <PageHead
        title="Searches"
        actions={
          <>
            <Button variant="outline" size="md" onClick={searches.reload} leftIcon={<IconRefresh />}>
              Refresh
            </Button>
            <Link href="/app" className={buttonVariants({ size: 'md', className: ACCENT })}>
              New search
            </Link>
          </>
        }
      >
        Your organisation&rsquo;s most recent searches, newest first. Results stay available after a search ends.
      </PageHead>

      {searches.error ? (
        <ErrorPanel error={searches.error} title="The searches could not be loaded" onRetry={searches.reload} />
      ) : !jobs ? (
        <div className="space-y-2.5" aria-busy="true" aria-label="Loading searches">
          {Array.from({ length: 5 }, (_, index) => (
            <Skeleton key={index} className="h-14 w-full rounded-lg" />
          ))}
        </div>
      ) : jobs.length === 0 ? (
        <Panel>
          <EmptyState
            title="No searches yet"
            description="Name a kind of business and a place, and the list appears here when it is ready."
            action={
              <Link href="/app" className={buttonVariants({ size: 'md', className: ACCENT })}>
                Start your first search
              </Link>
            }
          />
        </Panel>
      ) : (
        <Panel className="overflow-clip">
          <ul data-testid="history">
            {jobs.map((job) => (
              <li key={job.id} className="border-b border-line-soft last:border-b-0">
                <Link
                  href={`/app/searches/${job.id}`}
                  className={cn(
                    'grid gap-x-5 gap-y-1.5 px-4 py-3 transition-colors hover:bg-surface-1',
                    'md:grid-cols-[minmax(0,1.2fr)_6.5rem_minmax(0,1.3fr)_6rem_8.5rem] md:items-center',
                  )}
                >
                  <span className="min-w-0 truncate text-sm font-medium text-text-0">{searchTitle(job)}</span>
                  <span>
                    <StatusBadge status={job.status} />
                  </span>
                  <span className="min-w-0">
                    <Outcome job={job} />
                  </span>
                  <span className="readout text-[12.5px] text-text-1 md:text-right">
                    {job.spent !== null ? `${count(job.spent)} spent` : `${count(job.reserved)} reserved`}
                  </span>
                  <time dateTime={job.created_at} className="text-[12.5px] text-text-1 md:text-right">
                    {dateTime(job.created_at)}
                  </time>
                </Link>
              </li>
            ))}
          </ul>
        </Panel>
      )}
    </>
  )
}
