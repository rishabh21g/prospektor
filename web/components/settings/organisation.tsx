'use client'

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { RadioGroup, RadioOption } from '@/components/wensity/radio-group'
import { ApiError } from '@/lib/api-error'
import { downloadExport } from '@/lib/client/download'
import { loadPage } from '@/lib/client/navigate'
import { useOrgId } from '@/lib/client/queries/search'
import { getExport } from '@/lib/client/resources'
import { useSession } from '@/lib/client/queries/session'
import { useDeleteOrg, useExportEverything, useOrg, useUpdateOrg } from '@/lib/client/queries/settings'
import { businesses, count, day } from '@/lib/format'
import { atLeast, reasonWords } from '@/lib/settings'
import type { Org } from '@/lib/types/api'
import { Confirm } from './confirm'
import { Forbidden, Group, LinesSkeleton, Problem, QueryError, Saved, SettingsPage, useActionFailed } from './section'

function DetailsGroup({ org, savedAt, onSaved }: { org: Org; savedAt: number | null; onSaved: () => void }) {
  const update = useUpdateOrg()
  const [name, setName] = useState(org.name)
  const [country, setCountry] = useState(org.country ?? '')
  const [unit, setUnit] = useState(org.settings.distance_unit)

  const code = country.trim().toUpperCase()
  const countryOk = code === '' || /^[A-Z]{2}$/.test(code)
  const changed = name.trim() !== org.name || code !== (org.country ?? '') || unit !== org.settings.distance_unit
  const fields = update.error instanceof ApiError ? update.error.fields : {}

  return (
    <Group title="Details" hint="The country and unit are what the place picker starts from on a new search.">
      <form
        className="max-w-sm space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          update.mutate(
            { name: name.trim(), ...(code ? { country: code } : {}), settings: { distance_unit: unit } },
            { onSuccess: onSaved },
          )
        }}
      >
        <Input label="Organisation name" value={name} onChange={(event) => setName(event.target.value)} maxLength={120} autoComplete="organization" error={fields.name} />
        <Input
          label="Default country"
          value={country}
          onChange={(event) => setCountry(event.target.value)}
          maxLength={2}
          autoComplete="country"
          spellCheck={false}
          inputClassName="uppercase"
          hint="A two-letter country code, for example GB or US."
          error={countryOk ? fields.country : 'Use a two-letter country code.'}
        />
        <RadioGroup label="Distances" variant="segment" orientation="horizontal" value={unit} onValueChange={(value) => setUnit(value === 'mi' ? 'mi' : 'km')}>
          <RadioOption value="km" label="Kilometres" />
          <RadioOption value="mi" label="Miles" />
        </RadioGroup>
        {update.isError && Object.keys(fields).length === 0 ? <Problem>{reasonWords(update.error)}</Problem> : null}
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={!changed || !name.trim() || !countryOk} loading={update.isPending}>
            Save
          </Button>
          <Saved at={savedAt} />
        </div>
      </form>
    </Group>
  )
}

function RetentionGroup({ org }: { org: Org }) {
  return (
    <Group title="How long data is kept">
      <p className="max-w-[60ch] text-ink-2">
        Businesses and their contact details are kept for {count(org.settings.lead_retention_days)} days after the search that found them finishes, saved lists included. Running the search again refreshes them.
      </p>
    </Group>
  )
}

/** Prepares the file, watches it until it is written, then offers it. */
function ExportGroup() {
  const orgId = useOrgId()
  const start = useExportEverything()
  const failed = useActionFailed()
  const jobId = start.data?.id ?? null
  const job = useQuery({
    queryKey: ['export', orgId, jobId],
    queryFn: ({ signal }) => getExport(jobId!, signal),
    enabled: jobId !== null,
    refetchInterval: (query) => (query.state.data && ['done', 'failed', 'expired'].includes(query.state.data.status) ? false : 1500),
  })
  const status = job.data?.status ?? start.data?.status
  const error = start.error
  const unverified = error instanceof ApiError && error.code === 'email_not_verified'
  return (
    <Group title="Export everything" hint="One CSV file of every business your organisation has found.">
      {status === 'done' && jobId ? (
        <Button variant="outline" onClick={() => void downloadExport(jobId, 'csv').catch((problem) => failed('The file was not downloaded.', problem))}>
          Download the file
        </Button>
      ) : (
        <Button variant="outline" loading={start.isPending || (jobId !== null && status !== 'failed' && status !== 'expired')} onClick={() => start.mutate()}>
          Prepare the file
        </Button>
      )}
      <p role="status" className="text-ink-2">
        {status === 'done' ? `The file is ready${typeof job.data?.row_count === 'number' ? `: ${businesses(job.data.row_count)}` : ''}.` : jobId && status !== 'failed' && status !== 'expired' ? 'The file is being written.' : ''}
      </p>
      {status === 'failed' || status === 'expired' ? <Problem>The file could not be written. Try again.</Problem> : null}
      {start.isError ? <Problem>{unverified ? 'Confirm your email before exporting. The link is in your inbox.' : reasonWords(error)}</Problem> : null}
    </Group>
  )
}

function DeleteGroup({ org }: { org: Org }) {
  const remove = useDeleteOrg()
  const [confirming, setConfirming] = useState(false)
  const error = remove.error
  const problem = !remove.isError
    ? null
    : error instanceof ApiError && error.code === 'invalid_credentials'
      ? 'That is not your password.'
      : error instanceof ApiError && error.fields.confirm_name
        ? 'That is not the name of this organisation.'
        : reasonWords(error)

  if (remove.isSuccess) {
    return (
      <Group title="Delete organisation" danger>
        <p role="status" className="text-ink">
          {org.name} is deleted. Its data is removed for good after {day(remove.data.purge_after)}.
        </p>
        <Button onClick={() => loadPage('/app')}>Continue</Button>
      </Group>
    )
  }

  return (
    <Group
      title="Delete organisation"
      danger
      hint="Running searches are stopped and API keys stop working at once. Searches, leads, lists, exports, connections and the suppression list become unreadable now and are removed for good after 30 days."
    >
      <Button variant="destructive" onClick={() => { remove.reset(); setConfirming(true) }}>
        Delete {org.name}
      </Button>
      <Confirm
        open={confirming}
        onClose={() => setConfirming(false)}
        title={`Delete ${org.name}?`}
        confirmLabel="Delete organisation"
        destructive
        typed={org.name}
        typedLabel="Type the organisation's name to confirm"
        password
        pending={remove.isPending}
        problem={problem}
        onConfirm={({ password }) => remove.mutate({ current_password: password, confirm_name: org.name }, { onSuccess: () => setConfirming(false) })}
      >
        <p>Every member loses access. This cannot be undone from here.</p>
      </Confirm>
    </Group>
  )
}

/** Organisation settings. Admins and owners only; deleting is an owner's. */
export function OrganisationSettings() {
  const { role } = useSession()
  const allowed = atLeast(role, 'admin')
  const org = useOrg()
  const [savedAt, setSavedAt] = useState<number | null>(null)
  if (!allowed) return <Forbidden />
  return (
    <SettingsPage title="Organisation">
      {org.isPending ? (
        <LinesSkeleton label="Loading the organisation" />
      ) : org.isError ? (
        <QueryError what="The organisation" error={org.error} retry={() => void org.refetch()} />
      ) : (
        <>
          {/* Keyed by the saved values, so the form starts again from what the server holds. */}
          <DetailsGroup key={`${org.data.name}|${org.data.country}|${org.data.settings.distance_unit}`} org={org.data} savedAt={savedAt} onSaved={() => setSavedAt(Date.now())} />
          <RetentionGroup org={org.data} />
          <ExportGroup />
          {role === 'owner' ? <DeleteGroup org={org.data} /> : null}
        </>
      )}
    </SettingsPage>
  )
}
