'use client'

import { useState } from 'react'
import Link from 'next/link'
import { Confirm } from '@/components/settings/confirm'
import { AdminsOnly, Problem, QueryError, RowsSkeleton, Saved } from '@/components/settings/section'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Button } from '@/components/wensity/button'
import { Select } from '@/components/wensity/select'
import { Switch } from '@/components/wensity/switch'
import { Eyebrow, PILLS, Panel, TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { ApiError } from '@/lib/api-error'
import { useConnection, useMappings, useResetMappings, useSaveMappings } from '@/lib/client/queries/integrations'
import { useSession } from '@/lib/client/queries/session'
import { groupMappings, isKeyRow, KEY_ROW_REASON, kindWords, mappingKey, mappingProblem, sameMappings, toolName, withMapping, writePolicyWords } from '@/lib/integrations'
import { atLeast, reasonWords } from '@/lib/settings'
import type { Mapping, SourceField } from '@/lib/types/integrations'

interface RowProps {
  mapping: Mapping
  sources: SourceField[]
  provider: string
  editable: boolean
  onChange: (change: Partial<Mapping>) => void
}

function MappingRow({ mapping, sources, provider, editable, onChange }: RowProps) {
  const name = mapping.target_label || mapping.target_field
  const key = isKeyRow(mapping)
  const source = sources.find((field) => field.name === mapping.source_field)
  return (
    <TableRow>
      <TableCell>
        <span className="block text-ink">{name}</span>
        {mapping.target_label ? <span className="type-hint block font-mono text-ink-3">{mapping.target_field}</span> : null}
      </TableCell>
      <TableCell>
        {mapping.source_field === null || mapping.source_field === undefined ? (
          <span className="text-ink-2">Always “{mapping.constant_value ?? ''}”</span>
        ) : editable && !key ? (
          <Select
            aria-label={`Prospektor field for ${name}`}
            options={sources.map((field) => ({ value: field.name, label: field.label }))}
            value={mapping.source_field}
            onValueChange={(value) => onChange({ source_field: value })}
            selectSize="sm"
            fullWidth={false}
          />
        ) : (
          (source?.label ?? mapping.source_field)
        )}
      </TableCell>
      <TableCell className="text-ink-2 max-md:hidden">{key ? 'Sent every time' : writePolicyWords(mapping.write_policy, provider)}</TableCell>
      <TableCell>
        <Switch
          aria-label={`Send ${name}`}
          checked={key || mapping.enabled}
          disabled={!editable || key}
          onCheckedChange={(checked) => onChange({ enabled: checked })}
          switchSize="sm"
        />
        {key ? <span className="type-hint mt-1 block max-w-[24ch] text-ink-2">{KEY_ROW_REASON}</span> : null}
      </TableCell>
    </TableRow>
  )
}

/** Which Prospektor value fills which field of the tool, per kind of record. */
export function MappingEditor({ connectionId }: { connectionId: string }) {
  const { role } = useSession()
  const admin = atLeast(role, 'admin')
  const connection = useConnection(connectionId)
  const mappings = useMappings(connectionId)
  const save = useSaveMappings(connectionId)
  const reset = useResetMappings(connectionId)
  const [draft, setDraft] = useState<Mapping[] | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [savedAt, setSavedAt] = useState<number | null>(null)
  const [resetting, setResetting] = useState(false)
  const [resetProblem, setResetProblem] = useState<string | null>(null)

  const provider = connection.data?.provider ?? ''
  const tool = toolName(provider)
  const header = <PageHeader title="Field mapping" context={connection.data?.label} back={{ href: '/app/integrations', label: 'Integrations' }} />

  const gone = [connection.error, mappings.error].some((error) => error instanceof ApiError && error.status === 404)
  if (gone) {
    return (
      <>
        {header}
        <PageBody narrow>
          <div className="space-y-4 py-8">
            <p className="say text-ink">This connection is no longer here. It may have been disconnected.</p>
            <Link href="/app/integrations" className="font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink">
              Back to Integrations
            </Link>
          </div>
        </PageBody>
      </>
    )
  }
  if (mappings.isError || connection.isError) {
    return (
      <>
        {header}
        <PageBody>
          <QueryError
            what="The field mapping"
            error={mappings.error ?? connection.error}
            retry={() => {
              void connection.refetch()
              void mappings.refetch()
            }}
          />
        </PageBody>
      </>
    )
  }
  if (mappings.isPending || connection.isPending) {
    return (
      <>
        {header}
        <PageBody>
          <RowsSkeleton rows={8} label="Loading the field mapping" />
        </PageBody>
      </>
    )
  }

  const stored = mappings.data.data
  const sources = mappings.data.source_fields
  const rows = draft ?? stored
  const dirty = draft !== null && !sameMappings(draft, stored)
  const invalid = dirty ? mappingProblem(rows, sources.map((field) => field.name)) : null
  const busy = save.isPending || reset.isPending

  function change(key: string, patch: Partial<Mapping>) {
    setProblem(null)
    setDraft(withMapping(rows, key, patch))
  }

  async function submit() {
    if (!dirty || invalid || busy) return
    setProblem(null)
    try {
      await save.mutateAsync(rows)
      setDraft(null)
      setSavedAt(Date.now())
    } catch (error) {
      setProblem(error instanceof ApiError && error.fields.mappings ? error.fields.mappings : reasonWords(error))
    }
  }

  return (
    <>
      {header}
      <PageBody>
        <div className={`max-w-[960px] space-y-8 ${PILLS}`}>
          <p className="max-w-[60ch] text-ink-2">
            Each row fills one field in {tool} from one value Prospektor holds. Switch a row off and that field is left alone.
            {admin ? ' Changes apply to the next send.' : ''}
          </p>
          {!admin ? <AdminsOnly what="change the field mapping" /> : null}

          {groupMappings(rows).map(({ kind, rows: group }) => (
            <section key={kind} aria-labelledby={`mapping-${kind}`} className="space-y-3">
              <Eyebrow as="h2" id={`mapping-${kind}`}>
                {kindWords(kind)}
              </Eyebrow>
              <Table density="comfortable" className={TABLE_CARD}>
                <TableHeader>
                  <TableRow>
                    <TableHead>{tool} field</TableHead>
                    <TableHead>Filled from</TableHead>
                    <TableHead className="max-md:hidden">When</TableHead>
                    <TableHead>Sent</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {group.map((mapping) => (
                    <MappingRow
                      key={mappingKey(mapping)}
                      mapping={mapping}
                      sources={sources}
                      provider={provider}
                      editable={admin && !busy}
                      onChange={(patch) => change(mappingKey(mapping), patch)}
                    />
                  ))}
                </TableBody>
              </Table>
            </section>
          ))}
          {rows.length === 0 ? <p className="say text-ink">This connection has no field mapping. {admin ? 'Reset it to the defaults to send anything.' : ''}</p> : null}

          {admin ? (
            <Panel className="space-y-3 p-4 sm:p-4">
              <div className="flex flex-wrap items-center gap-3">
                <Button onClick={() => void submit()} disabled={!dirty || Boolean(invalid)} loading={save.isPending}>
                  Save
                </Button>
                {dirty ? (
                  <Button variant="ghost" onClick={() => setDraft(null)} disabled={busy}>
                    Discard changes
                  </Button>
                ) : null}
                <Button
                  variant="outline"
                  disabled={busy}
                  onClick={() => {
                    setResetProblem(null)
                    setResetting(true)
                  }}
                >
                  Reset to defaults
                </Button>
                <Saved at={savedAt} />
              </div>
              <Problem>{invalid ?? problem}</Problem>
            </Panel>
          ) : null}
        </div>
      </PageBody>

      <Confirm
        open={resetting}
        onClose={() => setResetting(false)}
        title="Reset the field mapping?"
        confirmLabel="Reset to defaults"
        pending={reset.isPending}
        problem={resetProblem}
        onConfirm={() =>
          reset.mutate(undefined, {
            onSuccess: () => {
              setDraft(null)
              setProblem(null)
              setResetting(false)
              setSavedAt(Date.now())
            },
            onError: (error) => setResetProblem(reasonWords(error)),
          })
        }
      >
        <p>Every row goes back to the way Prospektor set it up when {tool} was connected. Your changes here are lost. Nothing changes in {tool} until the next send.</p>
      </Confirm>
    </>
  )
}
