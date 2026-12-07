'use client'

import { PILLS } from '@/components/settings/look'
import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { SendToTool } from '@/components/integrations/send-to-tool'
import { ToolChoices } from '@/components/integrations/tool-choices'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Progress } from '@/components/wensity/progress'
import { RadioGroup, RadioOption } from '@/components/wensity/radio-group'
import { ApiError, isRefusal, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { downloadExport } from '@/lib/client/download'
import { createExport, getExport } from '@/lib/client/resources'
import { useOrgId } from '@/lib/client/queries/search'
import { downloaded } from '@/lib/cost'
import { businesses } from '@/lib/format'
import { keyedSender, singleFlight } from '@/lib/idempotency'
import type { ExportFormat, ExportJob, ExportSelection } from '@/lib/types/api'
import type { Connection } from '@/lib/types/integrations'
import { OwnKeyNotice } from './own-key-notice'

export interface SendTarget {
  selection: ExportSelection
  /** How many businesses that is, when known. */
  count: number | null
}

interface Props {
  target: SendTarget | null
  onClose: () => void
  /** Where "search the next area over" goes; absent outside a search. */
  nextSearchHref?: string
}

interface Problem {
  message: string
  requestId: string | null
  /** The file is gone; only preparing it again helps. */
  expired?: boolean
}

function startProblem(error: unknown): Problem {
  if (!(error instanceof ApiError)) return { message: UNREACHABLE_MESSAGE, requestId: null }
  if (error.code === 'email_not_verified') return { message: 'Confirm your email before downloading. The link is in your inbox.', requestId: null }
  if (error.code === 'search_not_ready') return { message: 'This search is still running. Download the list once it has finished.', requestId: null }
  return { message: error.message, requestId: error.requestId }
}

function downloadProblem(error: unknown): Problem {
  if (!(error instanceof ApiError)) return { message: UNREACHABLE_MESSAGE, requestId: null }
  if (error.code === 'gone') return { message: 'This file has expired.', requestId: null, expired: true }
  if (error.code === 'export_not_ready') return { message: 'The file is still being written. Try again in a moment.', requestId: null }
  return { message: error.message, requestId: error.requestId }
}

/** "Where should these go?" A download is always there; tools are one step away. */
export function SendDialog({ target, onClose, nextSearchHref }: Props) {
  const orgId = useOrgId()
  const queryClient = useQueryClient()
  const [format, setFormat] = useState<ExportFormat>('csv')
  const [job, setJob] = useState<ExportJob | null>(null)
  const [problem, setProblem] = useState<Problem | null>(null)
  const [starting, setStarting] = useState(false)
  const started = useRef<string | null>(null)
  /** The connected tool chosen in place of a download. */
  const [tool, setTool] = useState<Connection | null>(null)

  // A new target is a new conversation.
  const [shown, setShown] = useState(target)
  if (target && target !== shown) {
    setShown(target)
    setJob(null)
    setProblem(null)
    setTool(null)
  }

  const polled = useQuery({
    queryKey: ['export', orgId, job?.id],
    queryFn: ({ signal }) => getExport(job!.id, signal),
    enabled: job !== null && target !== null,
    refetchInterval: (query) => (query.state.data && ['done', 'failed', 'expired'].includes(query.state.data.status) ? false : 1000),
  })
  const current = polled.data ?? job
  const done = current?.status === 'done'
  const failed = current?.status === 'failed' || current?.status === 'expired'

  const [saved, setSaved] = useState<'saving' | 'saved' | 'refused'>('saving')

  /** Saves the file, and says why when the API refuses (still being written, or expired). */
  const save = useCallback(async (file: ExportJob) => {
    setSaved('saving')
    try {
      await downloadExport(file.id, file.format)
      setSaved('saved')
    } catch (error) {
      setSaved('refused')
      setProblem(downloadProblem(error))
    }
  }, [])

  // The file starts downloading by itself, once, when it is ready.
  useEffect(() => {
    if (!done || !current || started.current === current.id) return
    started.current = current.id
    void save(current)
    void queryClient.invalidateQueries({ queryKey: ['exports', orgId] })
  }, [done, current, orgId, queryClient, save])

  // One request at a time, and one Idempotency-Key for as long as the request is the same.
  const [send] = useState(() => singleFlight(keyedSender((body: { selection: ExportSelection; format: ExportFormat }, key) => createExport(body, key), isRefusal)))

  async function start() {
    if (!target || starting) return
    setStarting(true)
    setProblem(null)
    try {
      setJob(await send({ selection: target.selection, format }))
    } catch (error) {
      setProblem(startProblem(error))
    } finally {
      setStarting(false)
    }
  }

  const many = shown?.count ?? null
  const these = many === null ? 'these businesses' : many === 1 ? 'this business' : `these ${businesses(many)}`

  return (
    <Dialog open={target !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={PILLS} variant="form">
        {tool && shown ? (
          <SendToTool key={tool.id} connection={tool} selection={shown.selection} onBack={() => setTool(null)} onClose={onClose} />
        ) : done && current ? (
          <>
            <DialogHeader>
              <DialogTitle>{saved === 'saved' ? downloaded(current.row_count ?? 0) : saved === 'saving' ? 'Your file is ready' : 'The file was not downloaded'}</DialogTitle>
              <DialogDescription>
                {saved === 'saved' ? 'The file is in your downloads. ' : saved === 'saving' ? 'Downloading… ' : null}
                {saved === 'refused' && problem?.expired ? (
                  <Button type="button" variant="link" size="sm" onClick={() => { setJob(null); setProblem(null) }} className="h-auto p-0 align-baseline text-ink underline underline-offset-2 hover:decoration-flag">
                    Prepare it again
                  </Button>
                ) : (
                  <Button type="button" variant="link" size="sm" onClick={() => { setProblem(null); void save(current) }} className="h-auto p-0 align-baseline text-ink underline underline-offset-2 hover:decoration-flag">
                    {saved === 'saved' ? 'Download it again' : 'Download'}
                  </Button>
                )}
              </DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-3">
              {saved === 'refused' && problem ? (
                <p role="alert" className="text-danger">
                  {problem.message}
                  {problem.requestId ? <span className="type-hint block text-ink-3">Request {problem.requestId}</span> : null}
                </p>
              ) : null}
              <p className="type-strong text-ink">What next</p>
              <ul className="space-y-2 text-ink-2">
                {nextSearchHref ? (
                  <li>
                    <Link href={nextSearchHref} className="text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">Search the next area over</Link>, with the same kind of business.
                  </li>
                ) : null}
                <li>
                  <Link href="/app/integrations" className="text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">Connect a tool</Link>, so next time is one click.
                </li>
                <li>
                  <Link href="/app/lists" className="text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">Keep the good ones as a list</Link>.
                </li>
              </ul>
            </DialogBody>
            <DialogFooter>
              <Button onClick={onClose}>Done</Button>
            </DialogFooter>
          </>
        ) : job && !failed ? (
          <>
            <DialogHeader>
              <DialogTitle>Preparing your file</DialogTitle>
              <DialogDescription>{current?.status === 'queued' ? 'Waiting for its turn.' : 'Writing the file.'} You can close this; the file is kept for 7 days.</DialogDescription>
            </DialogHeader>
            <DialogBody>
              <Progress indeterminate label="Preparing the file" size="sm" />
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>Close</Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle>Where should {these} go?</DialogTitle>
              <DialogDescription>A download is always available. It costs no credits.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-5">
              <RadioGroup label="Download as" value={format} onValueChange={(value) => setFormat(value as ExportFormat)} radioSize="sm">
                <RadioOption value="csv" label="CSV" description="Opens in any spreadsheet. One row for each business, with where each value came from." />
                <RadioOption value="jsonl" label="JSON lines" description="For programs. Every field, one business per line." />
              </RadioGroup>
              <OwnKeyNotice selection={target ? target.selection : null} />
              <ToolChoices open={target !== null} onChoose={setTool} />
              {problem || failed ? (
                <p role="alert" className="text-danger">
                  {problem?.message ?? current?.error ?? 'The file could not be prepared.'}
                  {problem?.requestId ? <span className="type-hint block text-ink-3">Request {problem.requestId}</span> : null}
                </p>
              ) : null}
            </DialogBody>
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>Cancel</Button>
              <Button onClick={start} loading={starting}>
                {problem || failed ? 'Try again' : `Download ${format === 'csv' ? 'CSV' : 'JSON lines'}`}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
