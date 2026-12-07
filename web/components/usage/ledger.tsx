'use client'

import { useState } from 'react'
import Link from 'next/link'
import { Problem, QueryError, RowsSkeleton, useActionFailed } from '@/components/settings/section'
import { Refreshing } from '@/components/shell/pending'
import { Button } from '@/components/wensity/button'
import { Select } from '@/components/wensity/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { useLedger, wholeLedger, type LedgerFilter } from '@/lib/client/queries/credits'
import { flatMembers, useMembers } from '@/lib/client/queries/settings'
import { day } from '@/lib/format'
import { isRefreshing } from '@/lib/pending'
import type { LedgerEntry } from '@/lib/types/settings'
import { actorWords, kindWords, LEDGER_KINDS, ledgerCsv, ledgerWhat, signed } from '@/lib/usage'
import { cn } from '@/lib/utils'

const KINDS = [{ value: 'all', label: 'Every kind' }, ...LEDGER_KINDS.map((kind) => ({ value: kind, label: kindWords(kind) }))]

function saveText(text: string, name: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

function What({ entry }: { entry: LedgerEntry }) {
  const words = ledgerWhat(entry)
  if (!entry.search_id) return <>{words}</>
  return (
    <Link href={`/app/searches/${entry.search_id}`} className="text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">
      {words}
    </Link>
  )
}

/** The ledger: every change to the balance, newest first, 25 at a time, filtered by the API. */
export function Ledger() {
  const [filter, setFilter] = useState<LedgerFilter>({ kind: null, actor_id: null })
  const ledger = useLedger(filter)
  const members = useMembers()
  const failed = useActionFailed()
  const [exporting, setExporting] = useState(false)
  const [note, setNote] = useState<string | null>(null)

  const people = flatMembers(members.data)
  const names = new Map(people.map((member) => [member.user_id, member.name || member.email]))
  const memberOptions = [{ value: 'all', label: 'Everyone' }, ...people.map((member) => ({ value: member.user_id, label: member.name || member.email }))]
  const entries = (ledger.data?.pages ?? []).flatMap((page) => page.data)
  const filtered = filter.kind !== null || filter.actor_id !== null

  /** Built in the browser from the ledger's pages; there is no export endpoint for it. */
  async function exportCsv() {
    setExporting(true)
    setNote(null)
    try {
      const all = await wholeLedger(filter)
      saveText(ledgerCsv(all.entries, names), 'prospektor-credit-ledger.csv')
      if (!all.complete) setNote(`The file holds the newest ${new Intl.NumberFormat('en').format(all.entries.length)} entries. Filter by kind or member to export older ones.`)
    } catch (error) {
      failed('The ledger was not exported.', error)
    }
    setExporting(false)
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <Select aria-label="Kind of entry" options={KINDS} value={filter.kind ?? 'all'} onValueChange={(value) => setFilter({ ...filter, kind: value === 'all' ? null : value })} selectSize="sm" fullWidth={false} />
        <Select aria-label="Member" options={memberOptions} value={filter.actor_id ?? 'all'} onValueChange={(value) => setFilter({ ...filter, actor_id: value === 'all' ? null : value })} selectSize="sm" fullWidth={false} />
        <Button variant="outline" size="sm" className="ml-auto" disabled={entries.length === 0} loading={exporting} onClick={() => void exportCsv()}>
          Export CSV
        </Button>
      </div>
      {note ? <p role="status" className="type-hint text-ink-2">{note}</p> : null}
      {ledger.isPending ? (
        <RowsSkeleton rows={5} label="Loading the ledger" />
      ) : ledger.isError ? (
        <QueryError what="The ledger" error={ledger.error} retry={() => void ledger.refetch()} />
      ) : entries.length === 0 ? (
        <p className="text-ink-2">{filtered ? 'No entries match these filters.' : 'Nothing has changed the balance yet.'}</p>
      ) : (
        <Refreshing active={isRefreshing(ledger, { refetches: true })}>
          <Table density="comfortable">
            <TableHeader>
              <TableRow>
                <TableHead>Date</TableHead>
                <TableHead>What</TableHead>
                <TableHead className="max-sm:hidden">By</TableHead>
                <TableHead className="text-right">Credits</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((entry) => (
                <TableRow key={entry.id}>
                  <TableCell className="tabular whitespace-nowrap font-mono text-[0.75rem] text-ink-2">{day(entry.created_at)}</TableCell>
                  <TableCell>
                    <What entry={entry} />
                  </TableCell>
                  <TableCell className="text-ink-2 max-sm:hidden">{actorWords(entry.actor, names)}</TableCell>
                  <TableCell className={cn('tabular text-right font-mono text-[0.75rem]', entry.delta > 0 ? 'text-verified' : 'text-ink')}>{signed(entry.delta)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Refreshing>
      )}
      {ledger.hasNextPage ? (
        <Button variant="outline" loading={ledger.isFetchingNextPage} onClick={() => void ledger.fetchNextPage()}>
          Show older entries
        </Button>
      ) : null}
      {ledger.isFetchNextPageError ? <Problem>Older entries could not be loaded. Try again.</Problem> : null}
    </div>
  )
}
