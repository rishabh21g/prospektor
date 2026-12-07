'use client'

import { useRef, useState } from 'react'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { Select } from '@/components/wensity/select'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { Refreshing } from '@/components/shell/pending'
import { ApiError } from '@/lib/api-error'
import { useSession } from '@/lib/client/queries/session'
import {
  flatMembers,
  useAddSuppression,
  useCheckSuppression,
  useImportSuppression,
  useMembers,
  useRemoveSuppression,
  useSuppression,
  type SuppressionFilter,
} from '@/lib/client/queries/settings'
import { listSuppression } from '@/lib/client/settings'
import { day } from '@/lib/format'
import { isRefreshing } from '@/lib/pending'
import { addedWords, atLeast, ORIGIN_OPTIONS, originWords, reasonWords, splitValues } from '@/lib/settings'
import type { SuppressionCheck, SuppressionEntry } from '@/lib/types/settings'
import { Confirm } from './confirm'
import { Group, Problem, QueryError, RowsSkeleton, SettingsPage } from './section'

const MAX_FILE_BYTES = 10 * 1024 * 1024

interface Result {
  words: string
  /** The values or lines that were not valid, each with its reason. */
  invalid: string[]
  /** More invalid lines than the API listed. */
  more: number
}

function ResultLine({ result }: { result: Result }) {
  return (
    <div role="status" className="space-y-1">
      <p className="text-ink">{result.words}.</p>
      {result.invalid.length > 0 ? (
        <ul className="type-hint space-y-0.5 text-ink-2">
          {result.invalid.map((line) => (
            <li key={line}>{line}</li>
          ))}
          {result.more > 0 ? <li>and {result.more} more.</li> : null}
        </ul>
      ) : null}
    </div>
  )
}

function AddGroup({ admin }: { admin: boolean }) {
  const add = useAddSuppression()
  const upload = useImportSuppression()
  const [text, setText] = useState('')
  const [result, setResult] = useState<Result | null>(null)
  const [fileProblem, setFileProblem] = useState<string | null>(null)
  const picker = useRef<HTMLInputElement>(null)
  const values = splitValues(text)

  function submit() {
    setFileProblem(null)
    add.mutate(values, {
      onSuccess: (answer) => {
        setResult({
          words: addedWords({ added: answer.added, already: answer.already_present, invalid: answer.invalid.length }),
          invalid: answer.invalid.map((bad) => `${bad.value}: ${bad.error}`),
          more: 0,
        })
        // What was not valid stays in the field to be corrected.
        setText(answer.invalid.map((bad) => bad.value).join(', '))
      },
    })
  }

  function importFile(file: File) {
    setResult(null)
    if (file.size > MAX_FILE_BYTES) return setFileProblem('That file is larger than 10 MB. Split it and import the parts.')
    setFileProblem(null)
    upload.mutate(file, {
      onSuccess: (answer) =>
        setResult({
          words: addedWords({ added: answer.added, already: answer.already_present, invalid: answer.invalid_count }),
          invalid: answer.invalid_sample.map((bad) => `Line ${bad.line}, ${bad.value}: ${bad.error}`),
          more: Math.max(0, answer.invalid_count - answer.invalid_sample.length),
        }),
      onError: (error) =>
        setFileProblem(error instanceof ApiError && error.code === 'payload_too_large' ? 'That file has too many rows. Split it and import the parts.' : error instanceof ApiError && error.fields.file ? 'That file is not plain text. Save it as CSV or text and try again.' : reasonWords(error)),
    })
  }

  return (
    <Group title="Leave someone out">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault()
          if (values.length > 0 && !add.isPending) submit()
        }}
      >
        <Input
          label="Email addresses or domains"
          value={text}
          onChange={(event) => setText(event.target.value)}
          placeholder="sam@northside.example, kingsway.example"
          hint="Several can be separated by commas. A domain leaves out every address at it."
          autoComplete="off"
          spellCheck={false}
          error={values.length > 1000 ? 'Add at most 1,000 at a time, or import a file.' : undefined}
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button type="submit" disabled={values.length === 0 || values.length > 1000} loading={add.isPending}>
            Add
          </Button>
          {admin ? (
            <>
              <Button type="button" variant="outline" loading={upload.isPending} onClick={() => picker.current?.click()}>
                {upload.isPending ? 'Importing' : 'Import a file'}
              </Button>
              <input
                ref={picker}
                type="file"
                accept=".csv,.txt,text/csv,text/plain"
                className="sr-only"
                tabIndex={-1}
                aria-label="A CSV or text file, one address or domain per line"
                onChange={(event) => {
                  const file = event.target.files?.[0]
                  event.target.value = ''
                  if (file) importFile(file)
                }}
              />
            </>
          ) : null}
        </div>
      </form>
      {admin ? <p className="type-hint text-ink-2">A file is CSV or text, one per line or a column named email or domain, up to 10 MB.</p> : null}
      {add.isError ? <Problem>{reasonWords(add.error)}</Problem> : null}
      <Problem>{fileProblem}</Problem>
      {result ? <ResultLine result={result} /> : null}
    </Group>
  )
}

interface Answer {
  check: SuppressionCheck
  entry: SuppressionEntry | null
}

/** The list holds hashes only, so it is asked, not searched. */
function CheckGroup({ admin, onRemove }: { admin: boolean; onRemove: (entry: SuppressionEntry) => void }) {
  const check = useCheckSuppression()
  const [value, setValue] = useState('')
  const [answer, setAnswer] = useState<Answer | null>(null)

  async function ask() {
    setAnswer(null)
    const asked = value.trim()
    try {
      const result = await check.mutateAsync(asked)
      if (!result) return
      // An entry on the organisation's own list can be shown, found by the same hash.
      const entry = result.by === 'org' ? await listSuppression({ value: asked, limit: 1 }).then((page) => page.data[0] ?? null).catch(() => null) : null
      setAnswer({ check: result, entry })
    } catch {
      // The mutation holds the error; it is shown below.
    }
  }

  const { check: found, entry } = answer ?? {}
  return (
    <Group title="Check the list" hint="The list is stored in a form that cannot be read back, so it is asked rather than searched.">
      <form
        className="flex flex-col gap-3 sm:flex-row sm:items-end"
        onSubmit={(event) => {
          event.preventDefault()
          if (value.trim() && !check.isPending) void ask()
        }}
      >
        <Input label="Is this address or domain on the list?" value={value} onChange={(event) => setValue(event.target.value)} autoComplete="off" spellCheck={false} containerClassName="flex-1" />
        <Button type="submit" variant="outline" disabled={!value.trim()} loading={check.isPending}>
          Check
        </Button>
      </form>
      {check.isError ? <Problem>{reasonWords(check.error)}</Problem> : null}
      {found ? (
        <div role="status" className="space-y-2">
          <p className="text-ink">
            {found.kind === null
              ? `No. ${found.value} is not an email address or a domain.`
              : !found.blocked
                ? `No. ${found.value} is not on the list.`
                : found.by === 'global'
                  ? `Yes. ${found.value} is on Prospektor's global opt-out list.`
                  : `Yes. ${found.value} is on your list.`}
          </p>
          {entry ? (
            <p className="text-ink-2">
              {originWords(entry)}, {day(entry.created_at)}
              {entry.reason ? `. ${entry.reason}` : ''}
              {admin ? (
                <Button variant="ghost" size="sm" className="ml-2" onClick={() => { onRemove(entry); setAnswer(null) }}>
                  Remove
                </Button>
              ) : null}
            </p>
          ) : null}
        </div>
      ) : null}
    </Group>
  )
}

const KIND_OPTIONS = [
  { value: 'all', label: 'Emails and domains' },
  { value: 'email', label: 'Emails' },
  { value: 'domain', label: 'Domains' },
]

const ORIGINS = [{ value: 'all', label: 'From anywhere' }, ...ORIGIN_OPTIONS]

function ListGroup({ admin, onRemove }: { admin: boolean; onRemove: (entry: SuppressionEntry) => void }) {
  const [filter, setFilter] = useState<SuppressionFilter>({ kind: null, origin: null })
  const list = useSuppression(filter)
  const members = useMembers()
  const names = new Map(flatMembers(members.data).map((member) => [member.user_id, member.name || member.email]))
  const entries = (list.data?.pages ?? []).flatMap((page) => page.data)
  const filtered = filter.kind !== null || filter.origin !== null

  return (
    <Group title="The list">
      <div className="flex flex-wrap gap-2">
        <Select aria-label="Kind" options={KIND_OPTIONS} value={filter.kind ?? 'all'} onValueChange={(value) => setFilter({ ...filter, kind: value === 'all' ? null : value })} selectSize="sm" fullWidth={false} />
        <Select aria-label="Where it came from" options={ORIGINS} value={filter.origin ?? 'all'} onValueChange={(value) => setFilter({ ...filter, origin: value === 'all' ? null : value })} selectSize="sm" fullWidth={false} />
      </div>
      {list.isPending ? (
        <RowsSkeleton label="Loading the list" />
      ) : list.isError ? (
        <QueryError what="The suppression list" error={list.error} retry={() => void list.refetch()} />
      ) : entries.length === 0 ? (
        <p className={filtered ? 'text-ink-2' : 'say text-ink'}>{filtered ? 'Nothing on the list matches these filters.' : 'No one is left out yet.'}</p>
      ) : (
        <Refreshing active={isRefreshing(list, { refetches: true })}>
          <Table density="comfortable">
            <TableHeader>
              <TableRow>
                <TableHead>Kind</TableHead>
                <TableHead className="max-sm:hidden">Added by</TableHead>
                <TableHead>Added</TableHead>
                <TableHead>Came from</TableHead>
                <TableHead className="max-md:hidden">Note</TableHead>
                {admin ? (
                  <TableHead>
                    <span className="sr-only">Actions</span>
                  </TableHead>
                ) : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((entry) => (
                <TableRow key={entry.id}>
                  <TableCell className="text-ink">{entry.kind === 'email' ? 'Email' : 'Domain'}</TableCell>
                  <TableCell className="text-ink-2 max-sm:hidden">{(entry.created_by && names.get(entry.created_by)) || ''}</TableCell>
                  <TableCell className="text-ink-2">{day(entry.created_at)}</TableCell>
                  <TableCell>{originWords(entry)}</TableCell>
                  <TableCell className="text-ink-2 max-md:hidden">{entry.reason ?? ''}</TableCell>
                  {admin ? (
                    <TableCell className="text-right">
                      <Button variant="ghost" size="sm" onClick={() => onRemove(entry)}>
                        Remove
                      </Button>
                    </TableCell>
                  ) : null}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Refreshing>
      )}
      {list.hasNextPage ? (
        <Button variant="outline" loading={list.isFetchingNextPage} onClick={() => void list.fetchNextPage()}>
          Show older entries
        </Button>
      ) : null}
      {list.isFetchNextPageError ? <Problem>Older entries could not be loaded. Try again.</Problem> : null}
      <p className="type-hint max-w-[60ch] text-ink-2">
        The addresses and domains themselves are not shown: only a fingerprint of each is kept, so this never becomes a list of the people who asked to be left alone. Prospektor also keeps a global opt-out list that applies to every organisation. It is not shown here.
      </p>
    </Group>
  )
}

/** Suppression. Everyone adds and checks; admins import and remove. */
export function SuppressionSettings() {
  const { role } = useSession()
  const admin = atLeast(role, 'admin')
  const remove = useRemoveSuppression()
  const [removing, setRemoving] = useState<SuppressionEntry | null>(null)
  const ask = (entry: SuppressionEntry) => {
    remove.reset()
    setRemoving(entry)
  }

  return (
    <SettingsPage title="Suppression list" says="Anything here is left out of every search, export and send.">
      <AddGroup admin={admin} />
      <CheckGroup admin={admin} onRemove={ask} />
      <ListGroup admin={admin} onRemove={ask} />
      {!admin ? <p className="type-hint text-ink-2">Only admins can import a file or remove an entry.</p> : null}
      <Confirm
        open={removing !== null}
        onClose={() => setRemoving(null)}
        title="Remove this entry?"
        confirmLabel="Remove"
        destructive
        pending={remove.isPending}
        problem={remove.isError ? reasonWords(remove.error) : null}
        onConfirm={() => removing && remove.mutate(removing.id, { onSuccess: () => setRemoving(null) })}
      >
        <p>This {removing?.kind === 'domain' ? 'domain' : 'address'} can appear in searches, exports and sends again.</p>
      </Confirm>
    </SettingsPage>
  )
}
