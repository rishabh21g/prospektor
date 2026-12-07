'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/wensity/button'
import { DialogBody, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Progress } from '@/components/wensity/progress'
import { ThinProgress } from '@/components/settings/look'
import { ApiError, isRefusal } from '@/lib/api-error'
import { createPush } from '@/lib/client/integrations'
import { connectionsKey, runsKey, usePushPreview, useRun } from '@/lib/client/queries/integrations'
import { useOrgId } from '@/lib/client/queries/search'
import { count } from '@/lib/format'
import { keyedSender, singleFlight } from '@/lib/idempotency'
import {
  contactPolicies,
  isRunActive,
  kindWord,
  previewFields,
  previewSentence,
  runCountsWords,
  runFraction,
  runSentence,
  runStatusWords,
  sendProblemWords,
  skipWords,
  toolName,
} from '@/lib/integrations'
import type { ExportSelection } from '@/lib/types/api'
import type { Connection, PreviewRecord, PushCreate, SyncRun } from '@/lib/types/integrations'
import { OwnKeyNotice } from '@/components/leads/own-key-notice'
import { runHref } from './runs-table'

const LINK = 'text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink'

interface Props {
  connection: Connection
  selection: ExportSelection
  /** Back to "Where should these go?". */
  onBack: () => void
  onClose: () => void
}

function Example({ record }: { record: PreviewRecord }) {
  const fields = previewFields(record)
  return (
    <li className="rounded-control border border-line bg-paper-raised px-3 py-2">
      <p className="eyebrow text-ink-3">{kindWord(record.object_kind)}</p>
      <dl className="type-hint mt-1 grid grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-x-3 gap-y-0.5">
        {fields.map(({ field, value }) => (
          <div key={field} className="contents">
            <dt className="truncate font-mono text-ink-2">{field}</dt>
            <dd className="truncate text-ink">{value}</dd>
          </div>
        ))}
      </dl>
    </li>
  )
}

function Sending({ run, onClose }: { run: SyncRun; onClose: () => void }) {
  const tool = toolName(run.provider)
  const active = isRunActive(run.status)
  const fraction = runFraction(run)
  return (
    <>
      <DialogHeader>
        <DialogTitle>{active ? `Sending to ${tool}` : runStatusWords(run.status)}</DialogTitle>
        <DialogDescription>{active ? 'You can close this. The send carries on, and it is kept under Integrations.' : runSentence(run)}</DialogDescription>
      </DialogHeader>
      <DialogBody className="space-y-3">
        {active ? (
          <>
            {fraction === undefined ? <Progress indeterminate size="sm" label={`Sending to ${tool}`} /> : <ThinProgress value={fraction} label={`Sending to ${tool}`} />}
            <p className="tabular font-mono text-[0.75rem] text-ink-2" role="status">
              {run.batches_total > 0 ? `${count(run.batches_done)} of ${count(run.batches_total)} batches. ${runCountsWords(run)}.` : 'Getting the records ready.'}
            </p>
          </>
        ) : null}
        <p>
          <Link href={runHref(run.id)} className={LINK}>
            {active ? 'Follow this send' : run.failed_count > 0 ? 'See what failed, record by record' : 'See each record'}
          </Link>
        </p>
        {run.status === 'paused' && run.error_code !== 'quota_exhausted' ? (
          <p>
            <Link href="/app/integrations" className={LINK}>
              Reconnect {tool}
            </Link>
          </p>
        ) : null}
      </DialogBody>
      <DialogFooter>
        <Button variant={active ? 'outline' : 'default'} onClick={onClose}>
          {active ? 'Close' : 'Done'}
        </Button>
      </DialogFooter>
    </>
  )
}

/** The send dialog once a connected tool is chosen: what would be sent, then the send itself. */
export function SendToTool({ connection, selection, onBack, onClose }: Props) {
  const orgId = useOrgId()
  const client = useQueryClient()
  const tool = toolName(connection.provider)
  const preview = usePushPreview(connection.id, selection)
  const [started, setStarted] = useState<SyncRun | null>(null)
  const [starting, setStarting] = useState(false)
  const [problem, setProblem] = useState<{ message: string; requestId: string | null } | null>(null)
  const run = useRun(started?.id ?? null, started ?? undefined)

  // One request at a time, and one Idempotency-Key for as long as the request is the same.
  const [send] = useState(() => singleFlight(keyedSender((body: PushCreate, key) => createPush(connection.id, body, key), isRefusal)))

  async function start() {
    if (starting) return
    setStarting(true)
    setProblem(null)
    try {
      setStarted(await send({ selection }))
      void client.invalidateQueries({ queryKey: runsKey(orgId) })
      void client.invalidateQueries({ queryKey: connectionsKey(orgId) })
    } catch (error) {
      setProblem({ message: sendProblemWords(error, connection.provider), requestId: error instanceof ApiError && error.status >= 500 ? error.requestId : null })
    } finally {
      setStarting(false)
    }
  }

  if (started) return <Sending run={run.data ?? started} onClose={onClose} />

  const choices = contactPolicies(connection)
  const policy = choices.options.find((entry) => entry.value === choices.value)!
  const nothing = preview.data ? preview.data.will_send === 0 : false

  return (
    <>
      <DialogHeader>
        <DialogTitle>Send to {tool}</DialogTitle>
        <DialogDescription>
          To {connection.label}. {policy.label}: {policy.description.charAt(0).toLowerCase() + policy.description.slice(1)}
        </DialogDescription>
      </DialogHeader>
      <DialogBody className="space-y-4">
        {preview.isPending ? (
          <div role="status" className="space-y-2">
            <p className="text-ink-2">Checking what would be sent.</p>
            <Progress indeterminate size="sm" label="Checking what would be sent" />
          </div>
        ) : preview.isError ? (
          <p role="alert" className="text-danger">
            {sendProblemWords(preview.error, connection.provider)}
          </p>
        ) : (
          <>
            <p className="type-strong text-ink">{previewSentence(preview.data, connection.provider)}</p>
            {preview.data.skipped.length > 0 || preview.data.notices.length > 0 ? (
              <ul className="space-y-1 text-ink-2">
                {preview.data.skipped.map((entry) => (
                  <li key={entry.reason}>{skipWords(entry, connection.provider)}</li>
                ))}
                {preview.data.notices.map((notice) => (
                  <li key={notice}>{notice}</li>
                ))}
              </ul>
            ) : null}
            {connection.provider === 'clay' && preview.data.will_send > 0 ? (
              // In Clay a row costs a submission, and the table's own columns may spend the customer's credits on it.
              <p className="text-ink-2">
                Each row uses one of the rows this webhook accepts. If your {tool} table has columns that run by themselves, they run on every new row and may use your{' '}
                {tool} credits.
              </p>
            ) : null}
            <OwnKeyNotice selection={selection} />
            {preview.data.records.length > 0 ? (
              <div className="space-y-2">
                <p className="text-ink-2">{preview.data.records.length === 1 ? 'The first record, as it will arrive:' : 'The first records, as they will arrive:'}</p>
                <ul className="space-y-2">
                  {preview.data.records.map((record, index) => (
                    <Example key={`${record.lead_id}:${record.object_kind}:${index}`} record={record} />
                  ))}
                </ul>
              </div>
            ) : null}
          </>
        )}
        {problem ? (
          <p role="alert" className="text-danger">
            {problem.message}
            {problem.requestId ? <span className="type-hint block text-ink-3">Request {problem.requestId}</span> : null}
          </p>
        ) : null}
      </DialogBody>
      <DialogFooter>
        <Button variant="outline" onClick={onBack} disabled={starting}>
          Back
        </Button>
        {preview.isError ? (
          <Button onClick={() => void preview.refetch()} loading={preview.isFetching}>
            Try again
          </Button>
        ) : (
          <Button onClick={() => void start()} loading={starting} disabled={preview.isPending || nothing}>
            {problem ? 'Try again' : `Send to ${tool}`}
          </Button>
        )}
      </DialogFooter>
    </>
  )
}
