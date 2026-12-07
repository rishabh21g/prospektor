'use client'

import Link from 'next/link'
import { StatusPill, TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, ThinProgress } from '@/components/settings/look'
import { QueryError, RowsSkeleton } from '@/components/settings/section'
import { Button } from '@/components/wensity/button'
import { Progress } from '@/components/wensity/progress'
import { flatRuns, useRuns } from '@/lib/client/queries/integrations'
import { count, day } from '@/lib/format'
import { isRunActive, leftOut, runFraction, runStatusWords, toolName } from '@/lib/integrations'
import type { Connection, SyncRun } from '@/lib/types/integrations'
import { RUN_TONE } from './run-tone'

export const runHref = (runId: string) => `/app/integrations/runs/${encodeURIComponent(runId)}`

function RunRow({ run, label }: { run: SyncRun; label: string | undefined }) {
  const fraction = runFraction(run)
  return (
    <TableRow>
      <TableCell>
        <Link href={runHref(run.id)} className="tabular whitespace-nowrap font-mono text-[0.75rem] text-ink underline decoration-transparent underline-offset-2 transition-colors duration-200 hover:decoration-ink">
          {day(run.created_at)}
        </Link>
      </TableCell>
      <TableCell>
        {toolName(run.provider)}
        {label ? <span className="block text-ink-2">{label}</span> : null}
      </TableCell>
      <TableCell>
        <StatusPill tone={RUN_TONE[run.status]}>{runStatusWords(run.status)}</StatusPill>
        {isRunActive(run.status) ? (
          fraction === undefined ? (
            <Progress indeterminate size="sm" label="Progress" className="mt-1.5 w-28" />
          ) : (
            <ThinProgress value={fraction} label="Progress" className="mt-1.5 w-32" />
          )
        ) : null}
      </TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem]">{count(run.created_count)}</TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem] max-sm:hidden">{count(run.updated_count)}</TableCell>
      <TableCell className="tabular text-right font-mono text-[0.75rem] max-sm:hidden">{count(leftOut(run))}</TableCell>
      <TableCell className={run.failed_count > 0 ? 'tabular text-right font-mono text-[0.75rem] text-danger' : 'tabular text-right font-mono text-[0.75rem]'}>{count(run.failed_count)}</TableCell>
    </TableRow>
  )
}

/** Sends, newest first. A send still working shows its state by re-reading the list. */
export function RunsTable({ connections }: { connections: Connection[] }) {
  const runs = useRuns()
  const rows = flatRuns(runs.data)
  const labels = new Map(connections.map((connection) => [connection.id, connection.label]))

  if (runs.isPending) return <RowsSkeleton label="Loading recent sends" />
  if (runs.isError) return <QueryError what="Recent sends" error={runs.error} retry={() => void runs.refetch()} />
  if (rows.length === 0) return <p className="text-ink-2">Nothing has been sent yet. Open a search and choose Send.</p>

  return (
    <div className="space-y-4">
      <Table density="comfortable" className={TABLE_CARD}>
        <TableHeader>
          <TableRow>
            <TableHead>Sent</TableHead>
            <TableHead>To</TableHead>
            <TableHead>State</TableHead>
            <TableHead className="text-right">Created</TableHead>
            <TableHead className="text-right max-sm:hidden">Updated</TableHead>
            <TableHead className="text-right max-sm:hidden">Left out</TableHead>
            <TableHead className="text-right">Failed</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.map((run) => (
            <RunRow key={run.id} run={run} label={labels.get(run.connection_id)} />
          ))}
        </TableBody>
      </Table>
      {runs.hasNextPage ? (
        <Button variant="outline" loading={runs.isFetchingNextPage} onClick={() => void runs.fetchNextPage()}>
          {runs.isFetchingNextPage ? 'Loading older sends' : 'Show older sends'}
        </Button>
      ) : null}
      {runs.isFetchNextPageError ? (
        <p role="alert" className="text-ink-2">
          Older sends could not be loaded. Try again.
        </p>
      ) : null}
    </div>
  )
}
