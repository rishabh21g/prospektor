'use client'

import { PILLS } from '@/components/settings/look'
/* Data sources: what a search draws on, and the sources that run on the
   organisation's own key. For those, names, descriptions, licences and the statement an owner
   accepts all come from GET /sources. The open datasets are not listed: one line, and a link to
   their credits at /attributions. */

import Link from 'next/link'
import { useState } from 'react'
import { Refreshing } from '@/components/shell/pending'
import { Badge } from '@/components/wensity/badge'
import { Button } from '@/components/wensity/button'
import { Checkbox } from '@/components/wensity/checkbox'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { Select } from '@/components/wensity/select'
import { Switch } from '@/components/wensity/switch'
import { ApiError } from '@/lib/api-error'
import { useConnections } from '@/lib/client/queries/integrations'
import { useSession } from '@/lib/client/queries/session'
import { flatMembers, useMembers } from '@/lib/client/queries/settings'
import {
  useAcknowledgeSource,
  useDeleteSourceKey,
  usePurgeSource,
  useSaveSourceKey,
  useSourcePurge,
  useSources,
  useTestSource,
  useUpdateSource,
} from '@/lib/client/queries/sources'
import { count, day } from '@/lib/format'
import { askWords, atLeast, reasonWords } from '@/lib/settings'
import { INTEGRATIONS_HREF, linkStateWords, linkableConnections, linkedConnection, usesConnection } from '@/lib/source-links'
import { ATTRIBUTION_HREF, STATE_WORDS, capText, capsFrom, groupOf, hasKey, hasSearchCap, needsAcceptance, purgeRunning, stateOf, statementParts, type CapKey, type CapText } from '@/lib/sources'
import type { Connection } from '@/lib/types/integrations'
import type { Source } from '@/lib/types/sources'
import { Confirm } from './confirm'
import { AdminsOnly, Group, Problem, QueryError, RowsSkeleton, Saved, SettingsPage, useActionFailed } from './section'

const LINK = 'font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink'

function Licence({ source }: { source: Source }) {
  return (
    <p className="type-hint text-ink-2">
      <a href={source.licence.url} target="_blank" rel="noreferrer" className={LINK}>
        {source.licence.name}
      </a>
      {source.licence.attribution ? ` · ${source.licence.attribution}` : ''}
      {source.last_refreshed_at ? ` · refreshed ${day(source.last_refreshed_at)}` : ''}
    </p>
  )
}

function Row({ source, tag, state, children }: { source: Source; tag?: React.ReactNode; state?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <li className="space-y-3 border-t border-line py-4 first:border-t-0 first:pt-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h4 className="type-strong text-ink">{source.label}</h4>
        {tag}
        {state ? <span className="text-ink-2">{state}</span> : null}
      </div>
      {source.description ? <p className="max-w-[60ch] text-ink-2">{source.description}</p> : null}
      <Licence source={source} />
      {children}
    </li>
  )
}

/** The statement an owner accepts, in the API's words, then the key. The key lives in this dialog's state only.
    With `connections`, the source takes no key: the second step links it to one of them. */
function SetupDialog({ source, open, onClose, connections }: { source: Source; open: boolean; onClose: () => void; connections?: Connection[] }) {
  const { role, user } = useSession()
  const members = useMembers(open)
  const acknowledge = useAcknowledgeSource(source.name)
  const save = useSaveSourceKey(source.name)
  const link = useUpdateSource(source.name)
  const [ticked, setTicked] = useState(false)
  const [key, setKey] = useState('')
  const [chosen, setChosen] = useState<string | null>(null)
  const statement = statementParts(source.acknowledgement.text)
  const accepting = needsAcceptance(source)
  const owners = flatMembers(members.data).filter((member) => member.role === 'owner').map((member) => member.name || member.email)
  const busy = acknowledge.isPending || save.isPending || link.isPending
  const connectionId = chosen ?? connections?.[0]?.id ?? null

  function close() {
    setTicked(false)
    setKey('')
    setChosen(null)
    acknowledge.reset()
    save.reset()
    link.reset()
    onClose()
  }

  function accepted() {
    setTicked(false)
    // A source already linked needed only the new statement.
    if (connections && hasKey(source)) close()
  }

  const keyProblem = save.error instanceof ApiError ? (save.error.fields['credentials.api_key'] ?? reasonWords(save.error)) : save.isError ? reasonWords(save.error) : null

  return (
    <Dialog open={open} disablePointerDismissal onOpenChange={(next) => !next && !busy && close()}>
      <DialogContent className={PILLS} variant="form" showClose={false}>
        {accepting ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (ticked && !busy && source.acknowledgement.version) acknowledge.mutate(source.acknowledgement.version, { onSuccess: accepted })
            }}
          >
            <DialogHeader>
              <DialogTitle>{connections ? `Before you link ${source.label}` : `Before you add a key for ${source.label}`}</DialogTitle>
              <DialogDescription>Read this first. Only an organisation owner can accept it.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              <div data-testid="source-statement" className="max-h-[45vh] space-y-3 overflow-y-auto rounded-control border border-line bg-paper-sunk p-4 text-ink">
                {statement.paragraphs.map((paragraph) => (
                  <p key={paragraph}>{paragraph}</p>
                ))}
              </div>
              {atLeast(role, 'owner') ? (
                <>
                  <p className="text-ink-2">Accepting as {user.name || user.email}.</p>
                  <Checkbox label={statement.accept} checked={ticked} onCheckedChange={(on) => setTicked(on === true)} />
                </>
              ) : (
                <p className="rounded-control border border-line bg-paper-sunk px-3 py-2 text-ink-2">Only an owner can accept this. {askWords(owners)}</p>
              )}
              {acknowledge.isError ? <Problem>{reasonWords(acknowledge.error)}</Problem> : null}
            </DialogBody>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={close} disabled={busy}>
                {atLeast(role, 'owner') ? 'Cancel' : 'Close'}
              </Button>
              {atLeast(role, 'owner') ? (
                <Button type="submit" disabled={!ticked} loading={acknowledge.isPending}>
                  Accept and continue
                </Button>
              ) : null}
            </DialogFooter>
          </form>
        ) : connections ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (connectionId && !busy) link.mutate({ connection_id: connectionId, enabled: true }, { onSuccess: close })
            }}
          >
            <DialogHeader>
              <DialogTitle>Use your {source.label} connection</DialogTitle>
              <DialogDescription>Searches that name {source.label} will use this connection, and your {source.label} credits.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              {connections.length > 1 ? (
                <Select label="Connection" options={connections.map((entry) => ({ value: entry.id, label: entry.label }))} value={connectionId} onValueChange={setChosen} />
              ) : connections.length === 1 ? (
                <p className="text-ink-2">{connections[0].label}</p>
              ) : (
                <p className="text-ink-2">
                  No working {source.label} connection.{' '}
                  <Link href={INTEGRATIONS_HREF} className={LINK}>
                    Connect {source.label} in Integrations
                  </Link>
                </p>
              )}
              {link.isError ? <Problem>{reasonWords(link.error)}</Problem> : null}
            </DialogBody>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={close} disabled={busy}>
                Cancel
              </Button>
              <Button type="submit" disabled={!connectionId} loading={link.isPending}>
                Use this connection
              </Button>
            </DialogFooter>
          </form>
        ) : (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (key.trim() && !busy) save.mutate(key.trim(), { onSuccess: close })
            }}
          >
            <DialogHeader>
              <DialogTitle>{hasKey(source) ? `Replace the ${source.label} key` : `Add your ${source.label} key`}</DialogTitle>
              <DialogDescription>The key is tested with one request, then stored encrypted. It is never shown again.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              <Input label="API key" type="password" value={key} onChange={(event) => setKey(event.target.value)} autoComplete="off" spellCheck={false} />
              <Problem>{keyProblem}</Problem>
            </DialogBody>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={close} disabled={busy}>
                Cancel
              </Button>
              <Button type="submit" disabled={!key.trim()} loading={save.isPending}>
                Test and save
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

const CAPS: { key: CapKey; label: string; hint: string }[] = [
  { key: 'max_calls_per_search', label: 'Requests per search', hint: 'A search stops asking this source after this many requests.' },
  { key: 'max_usd_per_search', label: 'US dollars per search', hint: "At the provider's list price for the requests it bills." },
  { key: 'max_calls_per_month', label: 'Requests per month', hint: 'No search asks this source again this month once this many requests are made.' },
]

function Caps({ source }: { source: Source }) {
  const update = useUpdateSource(source.name)
  const [text, setText] = useState<CapText>(() => capText(source.settings))
  const [savedAt, setSavedAt] = useState<number | null>(null)
  const caps = capsFrom(text)

  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault()
        if (caps && !update.isPending) update.mutate({ settings: caps }, { onSuccess: () => setSavedAt(Date.now()) })
      }}
    >
      <div className="grid gap-3 sm:grid-cols-3">
        {CAPS.map((cap) => (
          <Input key={cap.key} label={cap.label} hint={cap.hint} inputMode="decimal" value={text[cap.key]} onChange={(event) => setText((held) => ({ ...held, [cap.key]: event.target.value }))} />
        ))}
      </div>
      {!hasSearchCap(source) ? <p className="text-caution">With no cap per search here, each search has to set its own.</p> : null}
      {caps === null ? <Problem>Each cap is a number, zero or more. Requests are whole numbers.</Problem> : null}
      {update.isError ? <Problem>{reasonWords(update.error)}</Problem> : null}
      <div className="flex items-center gap-3">
        <Button type="submit" variant="outline" size="sm" disabled={caps === null} loading={update.isPending}>
          Save caps
        </Button>
        <Saved at={savedAt} />
      </div>
    </form>
  )
}

/** Purge, with the count the API gives for the confirmation, and its progress while it runs. */
function Purge({ source }: { source: Source }) {
  const state = useSourcePurge(source.name)
  const purge = usePurgeSource(source.name)
  const update = useUpdateSource(source.name)
  const failed = useActionFailed()
  const [asking, setAsking] = useState<'purge' | 'off_and_purge' | null>(null)
  const running = purgeRunning(state.data)
  const last = state.data?.last_purge
  const values = state.data?.tagged_values ?? 0
  const leads = state.data?.tagged_leads ?? 0

  async function confirmed() {
    try {
      if (asking === 'off_and_purge') await update.mutateAsync({ enabled: false })
      await purge.mutateAsync(crypto.randomUUID())
      setAsking(null)
    } catch (error) {
      failed('The data was not deleted', error)
    }
  }

  return (
    <div className="space-y-3">
      {running ? (
        <p role="status" className="text-ink-2">
          Deleting everything fetched with this key. {count(values)} values left.
        </p>
      ) : last?.status === 'done' ? (
        <p className="text-ink-2">
          Last deleted {day(last.finished_at ?? last.started_at)}: {count(last.deleted_values ?? 0)} values.
        </p>
      ) : last?.status === 'failed' ? (
        <Problem>The last delete did not finish. Nothing was removed; try again.</Problem>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button variant="outline" size="sm" disabled={running || state.isPending} onClick={() => setAsking('purge')}>
          Purge {source.label} data
        </Button>
        {source.enabled ? (
          <Button variant="outline" size="sm" disabled={running || state.isPending} onClick={() => setAsking('off_and_purge')}>
            Turn off and purge
          </Button>
        ) : null}
      </div>
      <Confirm
        open={asking !== null}
        onClose={() => setAsking(null)}
        title={asking === 'off_and_purge' ? `Turn off ${source.label} and delete its data?` : `Delete everything from ${source.label}?`}
        confirmLabel={asking === 'off_and_purge' ? 'Turn off and delete' : 'Delete'}
        destructive
        pending={purge.isPending || update.isPending}
        onConfirm={() => void confirmed()}
      >
        <p>
          {count(values)} values in {count(leads)} businesses will be deleted, with every export file that may hold them. Businesses only this source found are removed whole. This cannot be undone,
          and it does not reach copies already downloaded or sent to another tool.
        </p>
      </Confirm>
    </div>
  )
}

function OwnKeyRow({ source, canManage }: { source: Source; canManage: boolean }) {
  const update = useUpdateSource(source.name)
  const test = useTestSource(source.name)
  const remove = useDeleteSourceKey(source.name)
  const members = useMembers(canManage)
  const failed = useActionFailed()
  const [setup, setSetup] = useState(false)
  const [removing, setRemoving] = useState(false)
  const state = stateOf(source)
  const statement = source.acknowledgement
  const acceptedBy = flatMembers(members.data).find((member) => member.user_id === statement.acknowledged_by)
  const risky = source.licence.resale === 'customer_risk'

  return (
    <Row
      source={source}
      tag={risky ? <Badge variant="warning" size="sm">Stored at your risk</Badge> : null}
      state={STATE_WORDS[state]}
    >
      {canManage ? (
        <div className="space-y-4">
          {state === 'needs_acceptance' && hasKey(source) ? <p className="text-caution">The statement for this source changed. It is stopped until an owner accepts the new one.</p> : null}
          {state === 'needs_attention' && source.last_error ? <Problem>{source.last_error}</Problem> : null}
          {statement.current && statement.acknowledged_at ? (
            <p className="text-ink-2">
              Accepted{acceptedBy ? ` by ${acceptedBy.name || acceptedBy.email}` : ''} {day(statement.acknowledged_at)}.
            </p>
          ) : null}
          {!hasKey(source) || state === 'needs_acceptance' ? (
            <Button onClick={() => setSetup(true)}>{state === 'needs_acceptance' ? 'Read the statement' : 'Add key'}</Button>
          ) : (
            <>
              <Switch
                label={`Use ${source.label} in searches that ask for it`}
                description="A search uses this source only when it is switched on for that search too."
                checked={source.enabled}
                disabled={update.isPending}
                onCheckedChange={(on) => update.mutate({ enabled: on }, { onError: (error) => failed('The source was not changed', error) })}
              />
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-ink-2">Key ending {source.connection?.hint ?? '····'}</span>
                <Button variant="outline" size="sm" onClick={() => setSetup(true)}>
                  Replace key
                </Button>
                <Button variant="outline" size="sm" loading={test.isPending} onClick={() => test.mutate()}>
                  Test key
                </Button>
                <Button variant="ghost" size="sm" onClick={() => { remove.reset(); setRemoving(true) }}>
                  Remove key
                </Button>
              </div>
              {test.data ? <p role="status" className={test.data.ok ? 'text-verified' : 'text-danger'}>{test.data.message}</p> : null}
              {test.isError ? <Problem>{reasonWords(test.error)}</Problem> : null}
              <Caps key={JSON.stringify(source.settings)} source={source} />
            </>
          )}
          {/* Nothing can have been fetched before an owner accepted; what was fetched outlives the key. */}
          {hasKey(source) || statement.acknowledged_at ? <Purge source={source} /> : null}
        </div>
      ) : null}
      <SetupDialog source={source} open={setup} onClose={() => setSetup(false)} />
      <Confirm
        open={removing}
        onClose={() => setRemoving(false)}
        title={`Remove the ${source.label} key?`}
        confirmLabel="Remove key"
        destructive
        pending={remove.isPending}
        problem={remove.isError ? reasonWords(remove.error) : null}
        onConfirm={() => remove.mutate(undefined, { onSuccess: () => setRemoving(false) })}
      >
        <p>The key is deleted and the source is turned off. What it already fetched stays until you purge it, which you can do from this page afterwards.</p>
      </Confirm>
    </Row>
  )
}

/** A source on the organisation's connection under Integrations (Apollo): linked to it, not given a key. */
function LinkedRow({ source, canManage }: { source: Source; canManage: boolean }) {
  const update = useUpdateSource(source.name)
  const remove = useDeleteSourceKey(source.name)
  const connections = useConnections(canManage)
  const failed = useActionFailed()
  const [setup, setSetup] = useState(false)
  const [removing, setRemoving] = useState(false)
  const state = stateOf(source)
  const usable = linkableConnections(source, connections.data)
  const linked = linkedConnection(source, connections.data)
  const reconnect = source.connection?.status === 'needs_reauth'

  /** One working connection and nothing to accept: linked in one click. */
  function start() {
    if (!needsAcceptance(source) && usable.length === 1) {
      update.mutate({ connection_id: usable[0].id, enabled: true }, { onError: (error) => failed(`${source.label} was not linked`, error) })
    } else setSetup(true)
  }

  const connectLink = (
    <Link href={INTEGRATIONS_HREF} className={LINK}>
      Connect {source.label} in Integrations
    </Link>
  )

  return (
    <Row source={source} state={linkStateWords(source)}>
      {canManage ? (
        <div className="space-y-4">
          {state === 'needs_acceptance' && hasKey(source) ? <p className="text-caution">The statement for this source changed. It is stopped until an owner accepts the new one.</p> : null}
          {reconnect ? (
            <Problem>
              {source.label} asks to be reconnected.{' '}
              <Link href={INTEGRATIONS_HREF} className={LINK}>
                Reconnect it in Integrations
              </Link>
            </Problem>
          ) : null}
          {!hasKey(source) || state === 'needs_acceptance' ? (
            connections.isPending ? null : usable.length > 0 || state === 'needs_acceptance' ? (
              <Button onClick={start} loading={update.isPending}>
                {state === 'needs_acceptance' && hasKey(source) ? 'Read the statement' : `Use my ${source.label} connection`}
              </Button>
            ) : (
              <p className="text-ink-2">Connect {source.label} first, then come back to link it. {connectLink}</p>
            )
          ) : (
            <>
              <Switch
                label={`Use ${source.label} in searches that ask for it`}
                description="A search uses this source only when it is switched on for that search too."
                checked={source.enabled}
                disabled={update.isPending}
                onCheckedChange={(on) => update.mutate({ enabled: on }, { onError: (error) => failed('The source was not changed', error) })}
              />
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-ink-2">Linked to {linked ? linked.label : `your ${source.label} connection`}</span>
                {usable.length > 1 ? (
                  <Button variant="outline" size="sm" onClick={() => setSetup(true)}>
                    Change
                  </Button>
                ) : null}
                <Button variant="ghost" size="sm" onClick={() => { remove.reset(); setRemoving(true) }}>
                  Remove
                </Button>
              </div>
              <Caps key={JSON.stringify(source.settings)} source={source} />
            </>
          )}
          {hasKey(source) || source.acknowledgement.acknowledged_at ? <Purge source={source} /> : null}
        </div>
      ) : null}
      <SetupDialog source={source} open={setup} onClose={() => setSetup(false)} connections={usable} />
      <Confirm
        open={removing}
        onClose={() => setRemoving(false)}
        title={`Unlink ${source.label}?`}
        confirmLabel="Remove"
        destructive
        pending={remove.isPending}
        problem={remove.isError ? reasonWords(remove.error) : null}
        onConfirm={() => remove.mutate(undefined, { onSuccess: () => setRemoving(false) })}
      >
        <p>The source lets go of the connection and is turned off. The connection stays under Integrations, and what the source already fetched stays until you purge it.</p>
      </Confirm>
    </Row>
  )
}

/** Data sources. Everyone can read it; admins manage keys and caps; an owner accepts a statement. */
export function SourceSettings() {
  const { role } = useSession()
  const sources = useSources()
  const canManage = atLeast(role, 'admin')

  if (sources.isPending) {
    return (
      <SettingsPage title="Data sources">
        <RowsSkeleton label="Loading sources" />
      </SettingsPage>
    )
  }
  if (sources.isError) {
    return (
      <SettingsPage title="Data sources">
        <QueryError what="Your data sources" error={sources.error} retry={() => void sources.refetch()} />
      </SettingsPage>
    )
  }

  const listed = (group: ReturnType<typeof groupOf>) => sources.data.filter((source) => groupOf(source) === group)
  const included = listed('included')
  const ownKey = listed('own_key')
  const unavailable = listed('unavailable')

  return (
    <SettingsPage title="Data sources" says="What a search draws on, and the sources that run on a key of your own.">
      {!canManage ? <AdminsOnly what="add keys or change sources" /> : null}
      <Refreshing active={sources.isRefetching}>
        <div className="space-y-8">
          {included.length > 0 ? (
            <Group legend="park" title="Included in every search">
              <p className="max-w-[60ch] text-ink-2">
                Every search reads open place data and each business&rsquo;s own website. No key is needed.{' '}
                <Link href={ATTRIBUTION_HREF} className="type-hint underline decoration-line-strong underline-offset-4 hover:text-ink">
                  Data attribution
                </Link>
              </p>
            </Group>
          ) : null}
          {ownKey.length > 0 ? (
            <Group legend="contour" title="Sources that use your own key" hint="Data from your own keys is stored for your organisation only.">
              <ul>
                {ownKey.map((source) => (
                  usesConnection(source) ? <LinkedRow key={source.name} source={source} canManage={canManage} /> : <OwnKeyRow key={source.name} source={source} canManage={canManage} />
                ))}
              </ul>
            </Group>
          ) : null}
          {unavailable.length > 0 ? (
            <Group title="Not available yet">
              <ul>
                {unavailable.map((source) => (
                  <li key={source.name} className="border-t border-line py-3 text-ink-3 first:border-t-0 first:pt-0">
                    <span className="type-strong">{source.label}</span>
                    <span className="block">{source.unavailable_reason}</span>
                  </li>
                ))}
              </ul>
            </Group>
          ) : null}
        </div>
      </Refreshing>
    </SettingsPage>
  )
}
