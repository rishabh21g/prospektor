'use client'

import { useState } from 'react'
import dynamic from 'next/dynamic'
import { Group, QueryError, SettingsPage } from '@/components/settings/section'
import { Stat, StatStrip, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { useDailyUsage } from '@/lib/client/queries/credits'
import { useCredits, useMeta, useSession } from '@/lib/client/queries/session'
import { count, credits as creditWords } from '@/lib/format'
import { DEFAULT_LIMIT } from '@/lib/search-draft'
import type { Costs, Credits } from '@/lib/types/api'
import { breakdown, dailySeries, dayWindow, sumOf, USAGE_DAYS } from '@/lib/usage'
import { BreakdownList } from './breakdown'
import { Ledger } from './ledger'

const ChartSkeleton = () => <div role="status" aria-label="Loading the chart" className="appear-late h-[220px] animate-pulse rounded-control bg-paper-sunk" />

// The chart library is loaded on first use, not with the shell.
const DailyChart = dynamic(() => import('./daily-chart').then((module) => module.DailyChart), { ssr: false, loading: ChartSkeleton })

/** The balance first, in the flag colour, then what is held and what was used. */
function Balance({ held, usedInWindow, usedToday }: { held: Credits; usedInWindow: number | null; usedToday: number | null }) {
  return (
    <StatStrip label="Credits">
      <Stat label="Balance" value={count(held.balance)} unit={held.balance === 1 ? 'credit' : 'credits'} hint="left to spend" flag />
      <Stat label="Held" value={count(held.reserved)} hint="by running searches, returned if unused" />
      <Stat label={`Used · ${USAGE_DAYS} days`} value={usedInWindow === null ? '–' : count(usedInWindow)} hint="charged in this window" />
      <Stat label="Used today" value={usedToday === null ? '–' : count(usedToday)} hint="days are counted in UTC" />
    </StatStrip>
  )
}

function CostsTable({ costs }: { costs: Costs }) {
  const rows: [string, number][] = [
    ['Each business found', costs.per_lead],
    ['Each business scored', costs.per_scored_lead],
    ['Each email verified', costs.per_verified_email],
    ['Each email found', costs.per_found_email],
    ['Each single lookup', costs.per_enrich],
    ['Each AI draft (follow-ups cost one more)', costs.per_draft],
    ...Object.entries(costs.paid_calls).map<[string, number]>(([source, cost]) => [`Each paid call to ${source.replace(/_/g, ' ')}`, cost]),
  ]
  return (
    <div className="space-y-2">
      <Table density="compact">
        <TableHeader>
          <TableRow>
            <TableHead>What</TableHead>
            <TableHead className="text-right">Credits</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map(([label, cost]) => (
            <TableRow key={label}>
              <TableCell className="text-ink">{label}</TableCell>
              <TableCell className="tabular text-right font-mono text-[0.75rem] text-ink">{count(cost)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {costs.placeholder ? <p className="type-hint text-ink-2">These costs are placeholders until pricing is set.</p> : null}
    </div>
  )
}

/** Usage and credits: the balance, what things cost, what was used, and the ledger. */
export function UsageDashboard({ supportEmail }: { supportEmail: string | null }) {
  const held = useCredits()
  const meta = useMeta()
  const { user } = useSession()
  // The window is fixed when the page opens, so the query key does not change at midnight mid-read.
  const [range] = useState(() => dayWindow(new Date()))
  const usage = useDailyUsage(range)

  if (!held) return <SettingsPage title="Usage and credits">{null}</SettingsPage>

  const days = usage.data ? dailySeries(usage.data, range.from, range.to) : null
  const waiting = meta.email_verification_required && !user.email_verified
  const defaultCost = DEFAULT_LIMIT * held.costs.per_lead
  const low = !waiting && held.balance < defaultCost

  return (
    <SettingsPage title="Usage and credits">
      <div className="space-y-4">
        <Balance held={held} usedInWindow={usage.data ? sumOf(usage.data, 'credits_spent') : null} usedToday={days ? (days[days.length - 1]?.value ?? 0) : null} />
        {waiting ? <p className="text-ink">Confirm your email to get your {creditWords(meta.signup_credits)} starting credits.</p> : null}
        {low ? (
          <p className="text-caution">
            Your balance is low. A search for {count(DEFAULT_LIMIT)} businesses uses up to {creditWords(defaultCost)}.
          </p>
        ) : null}
        <p className="text-ink-2">
          To add credits, contact us
          {supportEmail ? (
            <>
              {' at '}
              <a href={`mailto:${supportEmail}`} className="font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink">
                {supportEmail}
              </a>
            </>
          ) : null}
          .
        </p>
      </div>

      <Group title="Used per day">
        {usage.isPending ? (
          <ChartSkeleton />
        ) : usage.isError ? (
          <QueryError what="Your usage" error={usage.error} retry={() => void usage.refetch()} />
        ) : (
          <DailyChart days={days ?? []} />
        )}
      </Group>

      <Group title="What used them" hint={`The last ${USAGE_DAYS} days.`}>
        {usage.isPending ? (
          <div role="status" aria-label="Loading the breakdown" className="appear-late h-24 animate-pulse rounded-control bg-paper-sunk" />
        ) : usage.isError ? (
          <p className="text-ink-2">The breakdown could not be loaded.</p>
        ) : (
          <BreakdownList breakdown={breakdown(usage.data, held.costs)} />
        )}
      </Group>

      <Group title="What things cost">
        <CostsTable costs={held.costs} />
      </Group>

      <Group title="Ledger" hint="Every change to the balance, newest first.">
        <Ledger />
      </Group>
    </SettingsPage>
  )
}
