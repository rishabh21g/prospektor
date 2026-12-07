'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import { Confirm } from '@/components/settings/confirm'
import { Problem, QueryError, RowsSkeleton } from '@/components/settings/section'
import { Refreshing } from '@/components/shell/pending'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Button } from '@/components/wensity/button'
import { Progress } from '@/components/wensity/progress'
import { Select } from '@/components/wensity/select'
import { Eyebrow, PILLS, Stat, StatStrip, StatusPill, TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow, ThinProgress } from '@/components/settings/look'
import { ApiError } from '@/lib/api-error'
import { runItemsKey, runsKey, useCancelRun, useRetryRun, useRun, useRunItems } from '@/lib/client/queries/integrations'
import { useOrgId } from '@/lib/client/queries/search'
import { count, day, safeHref } from '@/lib/format'
import {
  defaultItemFilter,
  isRunActive,
  isRunEnded,
  ITEM_FILTERS,
  itemReasonWords,
  itemStatusParam,
  itemStatusWords,
  kindWord,
  leftOut,
  runActionProblemWords,
  runFraction,
  runPollMs,
  runSentence,
  runStatusWords,
  toolName,
} from '@/lib/integrations'
import type { SyncItem, SyncRun } from '@/lib/types/integrations'
import { ITEM_TONE, RUN_TONE } from './run-tone'
import { runHref } from './runs-table'

const LINK = 'text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink'

function ItemRow({ item, provider }: { item: SyncItem; provider: string }) {
  const tool = toolName(provider)
  const link = safeHref(item.external_url)
  const reason = itemReasonWords(item, provider)
  const name = item.lead_name || item.object_key || item.record_key
  return (
    <TableRow>
      <TableCell>
        {item.lead_id ? (
          <Link href={`/app/leads/${encodeURIComponent(item.lead_id)}`} className="text-ink underline decoration-transparent underline-offset-2 hover:decoration-ink">
            {name}
          </Link>
        ) : (
          <span className="text-ink">{name}</span>
        )}
        <span className="block text-ink-2">
          {kindWord(item.object_kind)}
          {item.object_kind === 'contact' && item.object_key ? `, ${item.object_key}` : ''}
        </span>
      </TableCell>
      <TableCell>
        <StatusPill tone={ITEM_TONE[item.status] ?? 'neutral'}>{itemStatusWords(item.status)}</StatusPill>
        {reason ? <span className="block max-w-[52ch] text-ink-2">{reason}</span> : null}
        {item.status === 'failed' && item.error_message ? (
          <details className="type-hint mt-1 max-w-[52ch] text-ink-2">
            <summary className="cursor-pointer">Details</summary>
            <p className="mt-1 break-words">
              {tool} said: {item.error_message}
            </p>
          </details>
        ) : null}
      </TableCell>
      <TableCell className="whitespace-nowrap text-right">
        {link ? (
          <a href={link} target="_blank" rel="noopener noreferrer" className={LINK}>
            Open in {tool}
          </a>
        ) : null}
      </TableCell>
    </TableRow>
  )
}

function Items({ run }: { run: SyncRun }) {
  // The first view shows what needs attention when anything does; after that the choice is the person's.
  const [filter, setFilter] = useState(() => defaultItemFilter(run))
  const items = useRunItems(run.id, itemStatusParam(filter), runPollMs(run.status))
  const rows = (items.data?.pages ?? []).flatMap((page) => page.data)

  return (
    <section aria-labelledby="records" className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="space-y-1">
          <Eyebrow>Record by record</Eyebrow>
          <h2 id="records" className="font-display text-[1.375rem] leading-7 tracking-[-0.03em] text-ink">
            Records
          </h2>
        </div>
        <Select aria-label="Show" options={ITEM_FILTERS} value={filter} onValueChange={setFilter} selectSize="sm" fullWidth={false} />
      </div>
      {items.isPending ? (
        <RowsSkeleton rows={6} label="Loading records" />
      ) : items.isError ? (
        <QueryError what="The records of this send" error={items.error} retry={() => void items.refetch()} />
      ) : rows.length === 0 ? (
        <p className="text-ink-2">{filter !== 'all' ? 'No records in this state.' : isRunActive(run.status) ? 'The records are being prepared.' : 'This send holds no records.'}</p>
      ) : (
        <Refreshing active={items.isPlaceholderData}>
          <Table density="comfortable" className={TABLE_CARD}>
            <TableHeader>
              <TableRow>
                <TableHead>Business</TableHead>
                <TableHead>Result</TableHead>
                <TableHead>
                  <span className="sr-only">Link</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((item) => (
                <ItemRow key={item.id} item={item} provider={run.provider} />
              ))}
            </TableBody>
          </Table>
        </Refreshing>
      )}
      {items.hasNextPage ? (
        <Button variant="outline" loading={items.isFetchingNextPage} onClick={() => void items.fetchNextPage()}>
          {items.isFetchingNextPage ? 'Loading more records' : 'Show more records'}
        </Button>
      ) : null}
      {items.isFetchNextPageError ? (
        <p role="alert" className="text-ink-2">
          More records could not be loaded. Try again.
        </p>
      ) : null}
    </section>
  )
}

function Summary({ run }: { run: SyncRun }) {
  const router = useRouter()
  const retry = useRetryRun(run.id)
  const cancel = useCancelRun(run.id)
  const [problem, setProblem] = useState<string | null>(null)
  const [stopping, setStopping] = useState(false)
  const [stopProblem, setStopProblem] = useState<string | null>(null)
  const tool = toolName(run.provider)
  const fraction = runFraction(run)
  const canRetry = isRunEnded(run.status) && (run.failed_count > 0 || run.status === 'partial' || run.status === 'failed')

  return (
    <section aria-label="Summary" className="space-y-6">
      <div className="space-y-3">
        <StatusPill tone={RUN_TONE[run.status]}>{runStatusWords(run.status)}</StatusPill>
        <p className="say max-w-[60ch] text-ink" role="status">
          {runSentence(run)}
        </p>
      </div>
      {isRunActive(run.status) ? (
        <div className="max-w-sm space-y-1">
          {fraction === undefined ? (
            <Progress indeterminate size="sm" label="Progress of this send" />
          ) : (
            <ThinProgress value={fraction} label="Progress of this send" />
          )}
          <p className="tabular font-mono text-[11px] text-ink-2">
            {run.batches_total > 0 ? `${count(run.batches_done)} of ${count(run.batches_total)} batches sent` : 'Getting the records ready'}
          </p>
        </div>
      ) : null}
      <StatStrip label="What this send did">
        <Stat label="Created" value={count(run.created_count)} hint={`in ${tool}`} flag={run.failed_count === 0} />
        <Stat label="Updated" value={count(run.updated_count)} hint="already there" />
        <Stat label="Left out" value={count(leftOut(run))} hint="skipped or unchanged" />
        <Stat label="Failed" value={<span className={run.failed_count > 0 ? 'text-danger' : undefined}>{count(run.failed_count)}</span>} hint={run.failed_count > 0 ? 'see the records below' : 'none'} />
      </StatStrip>
      <ul className="space-y-1 text-ink-2">
        {run.search_id ? (
          <li>
            From{' '}
            <Link href={`/app/searches/${encodeURIComponent(run.search_id)}`} className={LINK}>
              this search
            </Link>
            .
          </li>
        ) : null}
        {run.parent_run_id ? (
          <li>
            A second attempt at the records that failed in{' '}
            <Link href={runHref(run.parent_run_id)} className={LINK}>
              an earlier send
            </Link>
            .
          </li>
        ) : null}
        {run.status === 'paused' && run.error_code !== 'quota_exhausted' ? (
          <li>
            <Link href="/app/integrations" className={LINK}>
              Reconnect {tool} on the Integrations page
            </Link>
            .
          </li>
        ) : null}
      </ul>

      {canRetry || !isRunEnded(run.status) ? (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2">
            {canRetry ? (
              <Button
                loading={retry.isPending}
                onClick={() => {
                  setProblem(null)
                  retry.mutate(undefined, {
                    onSuccess: (child) => router.push(runHref(child.id)),
                    onError: (error) => setProblem(runActionProblemWords('retry', error, run.provider)),
                  })
                }}
              >
                Send the failed ones again
              </Button>
            ) : null}
            {!isRunEnded(run.status) ? (
              <Button
                variant="outline"
                onClick={() => {
                  setStopProblem(null)
                  setStopping(true)
                }}
              >
                Cancel this send
              </Button>
            ) : null}
          </div>
          <Problem>{problem}</Problem>
        </div>
      ) : null}

      <Confirm
        open={stopping}
        onClose={() => setStopping(false)}
        title="Cancel this send?"
        confirmLabel="Cancel the send"
        destructive
        pending={cancel.isPending}
        problem={stopProblem}
        onConfirm={() =>
          cancel.mutate(undefined, {
            onSuccess: () => setStopping(false),
            onError: (error) => setStopProblem(runActionProblemWords('cancel', error, run.provider)),
          })
        }
      >
        <p>
          It stops before the next batch. What has already been sent stays in {tool}; the rest is not sent.
        </p>
      </Confirm>
    </section>
  )
}

/** One send: what happened, record by record. Re-read every 2 seconds while it works. */
export function RunDetail({ runId }: { runId: string }) {
  const orgId = useOrgId()
  const client = useQueryClient()
  const run = useRun(runId)
  const status = run.data?.status

  // When the state changes (most of all when the send ends) the records and the list are read once more.
  const seen = useRef(status)
  useEffect(() => {
    if (!status || seen.current === status) return
    const first = seen.current === undefined
    seen.current = status
    if (first) return
    void client.invalidateQueries({ queryKey: runItemsKey(orgId, runId) })
    void client.invalidateQueries({ queryKey: runsKey(orgId) })
  }, [status, client, orgId, runId])

  const header = (
    <PageHeader
      title="Send"
      context={run.data ? `To ${toolName(run.data.provider)}, ${day(run.data.created_at)}` : undefined}
      back={{ href: '/app/integrations', label: 'Integrations' }}
    />
  )

  if (run.isPending) {
    return (
      <>
        {header}
        <PageBody>
          <RowsSkeleton rows={6} label="Loading this send" />
        </PageBody>
      </>
    )
  }
  if (run.isError) {
    const gone = run.error instanceof ApiError && run.error.status === 404
    return (
      <>
        {header}
        <PageBody>
          {gone ? (
            <div className="space-y-4 py-8">
              <p className="say text-ink">This send is not here. Its history may have expired.</p>
              <Link href="/app/integrations" className="font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink">
                Back to Integrations
              </Link>
            </div>
          ) : (
            <QueryError what="This send" error={run.error} retry={() => void run.refetch()} />
          )}
        </PageBody>
      </>
    )
  }

  return (
    <>
      {header}
      <PageBody>
        <div className={`max-w-[960px] space-y-10 ${PILLS}`}>
          <Summary run={run.data} />
          <Items key={run.data.id} run={run.data} />
        </div>
      </PageBody>
    </>
  )
}
