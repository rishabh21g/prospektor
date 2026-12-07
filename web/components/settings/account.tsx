'use client'

import { useState } from 'react'
import { useTheme } from 'next-themes'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { RadioGroup, RadioOption } from '@/components/wensity/radio-group'
import { StatusPill, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { ApiError } from '@/lib/api-error'
import { loadPage } from '@/lib/client/navigate'
import { useSession } from '@/lib/client/queries/session'
import {
  useChangePassword,
  useDeleteAccount,
  useRenameAccount,
  useRevokeSession,
  useSessions,
  useSignOutEverywhere,
} from '@/lib/client/queries/settings'
import { useHydrated, useStoredPreference } from '@/lib/client/storage'
import { dayAgo } from '@/lib/format'
import { deviceWords, reasonWords } from '@/lib/settings'
import { Confirm } from './confirm'
import { Group, Problem, QueryError, RowsSkeleton, Saved, SettingsPage, useActionFailed } from './section'

function NameGroup() {
  const { user } = useSession()
  const rename = useRenameAccount()
  const [name, setName] = useState(user.name)
  const [savedAt, setSavedAt] = useState<number | null>(null)
  const changed = name.trim() !== user.name
  return (
    <Group title="Name">
      <form
        className="max-w-sm space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          rename.mutate(name.trim(), { onSuccess: () => setSavedAt(Date.now()) })
        }}
      >
        <Input label="Your name" value={name} onChange={(event) => setName(event.target.value)} autoComplete="name" maxLength={120} error={rename.isError ? reasonWords(rename.error) : undefined} />
        <Input label="Email" value={user.email} readOnly disabled hint="Your email address cannot be changed yet." />
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={!changed} loading={rename.isPending}>
            Save
          </Button>
          <Saved at={savedAt} />
        </div>
      </form>
    </Group>
  )
}

function PasswordGroup() {
  const change = useChangePassword()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [savedAt, setSavedAt] = useState<number | null>(null)
  const error = change.error
  const wrong = error instanceof ApiError && error.code === 'invalid_credentials'
  const weak = error instanceof ApiError && error.code === 'weak_password'
  return (
    <Group title="Password" hint="Changing your password signs you out everywhere else.">
      <form
        className="max-w-sm space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          change.mutate(
            { current_password: current, new_password: next },
            {
              onSuccess: () => {
                setCurrent('')
                setNext('')
                setSavedAt(Date.now())
              },
            },
          )
        }}
      >
        <Input label="Current password" type="password" value={current} onChange={(event) => setCurrent(event.target.value)} autoComplete="current-password" error={wrong ? 'That is not your current password.' : undefined} />
        <Input label="New password" type="password" value={next} onChange={(event) => setNext(event.target.value)} autoComplete="new-password" hint="At least 10 characters." error={weak ? error.message : undefined} />
        {change.isError && !wrong && !weak ? <Problem>{reasonWords(error)}</Problem> : null}
        <div className="flex items-center gap-3">
          <Button type="submit" disabled={!current || next.length < 10} loading={change.isPending}>
            Change password
          </Button>
          <Saved at={savedAt} />
        </div>
      </form>
    </Group>
  )
}

/** Browser preferences: kept in this browser only, never sent to the server. */
function PreferencesGroup() {
  const { theme, setTheme } = useTheme()
  const hydrated = useHydrated()
  const [density, setDensity] = useStoredPreference('pk.density')
  return (
    <Group title="Appearance" hint="These are kept in this browser.">
      <RadioGroup label="Theme" variant="segment" orientation="horizontal" value={hydrated ? (theme ?? 'light') : 'light'} onValueChange={(value) => setTheme(value)} className="max-w-sm">
        <RadioOption value="light" label="Light" />
        <RadioOption value="dark" label="Dark" />
        <RadioOption value="system" label="System" />
      </RadioGroup>
      <RadioGroup label="Table rows" variant="segment" orientation="horizontal" value={density === 'compact' ? 'compact' : 'comfortable'} onValueChange={(value) => setDensity(value)} className="max-w-sm">
        <RadioOption value="comfortable" label="Roomy" />
        <RadioOption value="compact" label="Compact" />
      </RadioGroup>
    </Group>
  )
}

function SessionsGroup() {
  const sessions = useSessions()
  const revoke = useRevokeSession()
  const everywhere = useSignOutEverywhere()
  const failed = useActionFailed()
  const [confirming, setConfirming] = useState(false)

  return (
    <Group title="Sessions" hint="Where you are signed in.">
      {sessions.isPending ? (
        <RowsSkeleton rows={2} label="Loading sessions" />
      ) : sessions.isError ? (
        <QueryError what="Your sessions" error={sessions.error} retry={() => void sessions.refetch()} />
      ) : (
        <Table density="comfortable">
          <TableHeader>
            <TableRow>
              <TableHead>Device</TableHead>
              <TableHead className="max-sm:hidden">IP address</TableHead>
              <TableHead>Last active</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {sessions.data.map((entry) => (
              <TableRow key={entry.id}>
                <TableCell>
                  <span className="text-ink">{deviceWords(entry.user_agent)}</span>
                  {entry.current ? <StatusPill tone="verified" className="ml-2 h-5 align-middle">This device</StatusPill> : null}
                </TableCell>
                <TableCell className="tabular font-mono text-[0.75rem] text-ink-2 max-sm:hidden">{entry.ip ?? ''}</TableCell>
                <TableCell className="text-ink-2">{dayAgo(entry.last_seen_at).replace(/^on /, '')}</TableCell>
                <TableCell className="text-right">
                  {entry.current ? null : (
                    <Button
                      variant="ghost"
                      size="sm"
                      loading={revoke.isPending && revoke.variables === entry.id}
                      disabled={revoke.isPending}
                      onClick={() => revoke.mutate(entry.id, { onError: (error) => failed('That session is still signed in.', error) })}
                    >
                      Sign out
                    </Button>
                  )}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <Button variant="outline" onClick={() => setConfirming(true)}>
        Sign out everywhere
      </Button>
      <Confirm
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Sign out everywhere?"
        confirmLabel="Sign out everywhere"
        pending={everywhere.isPending}
        problem={everywhere.isError ? reasonWords(everywhere.error) : null}
        onConfirm={() => everywhere.mutate(undefined, { onSuccess: () => loadPage('/login') })}
      >
        <p>Every device is signed out, this one included. You will need to sign in again.</p>
      </Confirm>
    </Group>
  )
}

function DeleteGroup() {
  const remove = useDeleteAccount()
  const [confirming, setConfirming] = useState(false)
  const error = remove.error
  const problem = !remove.isError
    ? null
    : error instanceof ApiError && error.code === 'last_owner'
      ? 'You are the only owner of an organisation that has other members. Make someone else an owner on the Team page first.'
      : error instanceof ApiError && error.code === 'invalid_credentials'
        ? 'That is not your password.'
        : reasonWords(error)
  return (
    <Group title="Delete my account" danger hint="Your account, your memberships and your sessions are deleted. An organisation where you are the only member is deleted with you.">
      <Button variant="destructive" onClick={() => { remove.reset(); setConfirming(true) }}>
        Delete my account
      </Button>
      <Confirm
        open={confirming}
        onClose={() => setConfirming(false)}
        title="Delete your account?"
        confirmLabel="Delete my account"
        destructive
        password
        pending={remove.isPending}
        problem={problem}
        onConfirm={({ password }) => remove.mutate(password, { onSuccess: () => loadPage('/') })}
      >
        <p>This cannot be undone.</p>
      </Confirm>
    </Group>
  )
}

/** Your account: name, password, appearance, sessions, delete. */
export function AccountSettings() {
  return (
    <SettingsPage title="Your account">
      <NameGroup />
      <PasswordGroup />
      <PreferencesGroup />
      <SessionsGroup />
      <DeleteGroup />
    </SettingsPage>
  )
}
