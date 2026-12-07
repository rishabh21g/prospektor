'use client'

import Link from 'next/link'
import { IconRefresh } from '@tabler/icons-react'
import { Button } from '@/components/wensity/button'
import { EmptyState } from '@/components/wensity/empty-state'
import { Skeleton } from '@/components/wensity/skeleton'
import type { LedgerEntry, Usage as UsageData } from '@/lib/app/api'
import { count, credits, dateTime } from '@/lib/app/format'
import { useResource } from '@/lib/app/use-resource'
import { cn } from '@/lib/utils'
import { ErrorPanel, PageHead, Panel, PanelTitle } from './bits'
import { useApp } from './session'

const REASON: Record<string, string> = {
  reserve: 'Reserved for a search',
  release: 'Reservation returned',
  settle: 'Charged for a search',
  grant: 'Top-up',
}

function Entry({ entry }: { entry: LedgerEntry }) {
  const known = REASON[entry.reason]
  return (
    <li className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5 border-b border-line-soft px-4 py-2.5 last:border-b-0 sm:grid-cols-[9rem_minmax(0,1fr)_auto] sm:items-baseline">
      <time dateTime={entry.created_at} className="order-3 col-span-2 text-[12px] text-text-1 sm:order-none sm:col-span-1 sm:text-[12.5px]">
        {dateTime(entry.created_at)}
      </time>
      <span className="min-w-0 text-[13px] text-text-0">
        {known ?? entry.reason}
        {entry.job_id ? (
          <>
            {' '}
            <Link href={`/app/searches/${entry.job_id}`} className="readout rounded-sm text-[12.5px] text-primary-text underline-offset-4 hover:underline">
              {entry.job_id}
            </Link>
          </>
        ) : null}
      </span>
      <span className={cn('readout text-right text-[13px] font-medium', entry.delta > 0 ? 'text-success' : entry.reason === 'settle' ? 'text-text-0' : 'text-text-1')}>
        {entry.delta > 0 ? '+' : ''}
        {count(entry.delta)}
      </span>
    </li>
  )
}

export function Usage() {
  const { api, me, refreshMe } = useApp()
  const usage = useResource<UsageData>('usage', (signal) => api.usage(100, signal))
  const data = usage.data ?? usage.previous
  const { costs } = me

  function reload() {
    usage.reload()
    refreshMe()
  }

  return (
    <>
      <PageHead
        title="Usage"
        actions={
          <Button variant="outline" size="md" onClick={reload} leftIcon={<IconRefresh />}>
            Refresh
          </Button>
        }
      >
        Credits for {me.org_name}. Top-ups are made by your operator; there is nothing to buy here yet.
      </PageHead>

      <div className="grid items-start gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
        <Panel className="p-4 sm:p-5">
          <PanelTitle>Available now</PanelTitle>
          <p className="mt-2 flex items-baseline gap-2">
            <span className="readout text-4xl font-semibold text-text-0" data-testid="usage-balance">
              {count(data?.balance ?? me.balance)}
            </span>
            <span className="text-sm text-text-1">credits</span>
          </p>
          <p className="mt-1.5 text-[12.5px] leading-relaxed text-text-1">Credits held by a running search are not counted until it ends.</p>
          <dl className="mt-4 space-y-1.5 border-t border-line-soft pt-3.5 text-[13px]">
            <div className="flex justify-between gap-4">
              <dt className="text-text-1">Each lead returned</dt>
              <dd className="readout text-text-0">{credits(costs.per_lead)}</dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="text-text-1">Each lead scored</dt>
              <dd className="readout text-text-0">+ {credits(costs.per_scored_lead)}</dd>
            </div>
            {costs.per_verified_email !== undefined ? (
              <div className="flex justify-between gap-4">
                <dt className="text-text-1">Each email verified</dt>
                <dd className="readout text-text-0">+ {credits(costs.per_verified_email)}</dd>
              </div>
            ) : null}
          </dl>
        </Panel>

        <Panel className="overflow-clip">
          <div className="border-b border-line bg-surface-1 px-4 py-2.5">
            <PanelTitle>Recent entries</PanelTitle>
          </div>
          {usage.error ? (
            <div className="p-4">
              <ErrorPanel error={usage.error} title="The ledger could not be loaded" onRetry={usage.reload} />
            </div>
          ) : !data ? (
            <div className="space-y-2.5 p-4" aria-busy="true" aria-label="Loading the ledger">
              {Array.from({ length: 5 }, (_, index) => (
                <Skeleton key={index} className="h-6 w-full" />
              ))}
            </div>
          ) : data.entries.length === 0 ? (
            <EmptyState title="No entries yet" description="Top-ups and the credits each search reserves and spends are listed here." />
          ) : (
            <ul data-testid="ledger">
              {data.entries.map((entry) => (
                <Entry key={entry.id} entry={entry} />
              ))}
            </ul>
          )}
        </Panel>
      </div>
    </>
  )
}
