'use client'

import { useState } from 'react'
import { Plus } from '@phosphor-icons/react'
import { CopyButton } from '@/components/osui/copy-button'
import { TerminalLogCard } from '@/components/osui/terminal-log'
import { Refreshing } from '@/components/shell/pending'
import { Button } from '@/components/wensity/button'
import { Checkbox } from '@/components/wensity/checkbox'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/wensity/collapsible'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { MonoChip, PILLS, TABLE_CARD, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { ApiError } from '@/lib/api-error'
import { useSession } from '@/lib/client/queries/session'
import { flatMembers, useApiKeys, useCreateApiKey, useMembers, useRevokeApiKey } from '@/lib/client/queries/settings'
import { day } from '@/lib/format'
import { atLeast, needsPassword, reasonWords } from '@/lib/settings'
import type { ApiKey, KeyScope } from '@/lib/types/settings'
import { Confirm } from './confirm'
import { Forbidden, Problem, QueryError, RowsSkeleton, SettingsPage } from './section'

const SCOPES: { value: KeyScope; label: string; description: string }[] = [
  { value: 'read', label: 'Read', description: 'See searches, leads, lists and usage.' },
  { value: 'write', label: 'Write', description: 'Run searches, change lists and export.' },
  { value: 'enrich', label: 'Lookups', description: 'Look up one business at a time. On its own, this is the key for Clay.' },
]

const scopeWords = (scopes: string[]) => SCOPES.filter((scope) => scopes.includes(scope.value)).map((scope) => scope.label).join(', ')

function createProblem(error: unknown): string {
  if (error instanceof ApiError && error.code === 'email_not_verified') return 'Confirm your email before creating a key. The link is in your inbox.'
  if (error instanceof ApiError && error.code === 'invalid_credentials') return 'That is not your password.'
  if (needsPassword(error)) return 'Enter your password to create a key.'
  if (error instanceof ApiError && error.fields.label) return 'Give the key a label.'
  return reasonWords(error)
}

function UseIt({ secret }: { secret: string }) {
  const origin = typeof window === 'undefined' ? '' : window.location.origin
  return (
    <Collapsible variant="inline">
      <CollapsibleTrigger>Use it</CollapsibleTrigger>
      <CollapsibleContent>
        <TerminalLogCard
          title="curl"
          className="mt-2"
          lines={[{ type: 'cmd', text: `curl -H "Authorization: Bearer ${secret}" ${origin}/api/v2/credits` }]}
          status="The command-line tool and the MCP server take the same key."
        />
      </CollapsibleContent>
    </Collapsible>
  )
}

/** Asks for a label and scopes, then shows the key once. The secret lives in this dialog's state only. */
function CreateDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const create = useCreateApiKey()
  const [label, setLabel] = useState('')
  const [scopes, setScopes] = useState<KeyScope[]>(['read', 'write'])
  const [password, setPassword] = useState('')
  const [askPassword, setAskPassword] = useState(false)
  const [secret, setSecret] = useState<string | null>(null)

  function close() {
    setLabel('')
    setScopes(['read', 'write'])
    setPassword('')
    setAskPassword(false)
    setSecret(null)
    create.reset()
    onClose()
  }

  function submit() {
    create.mutate(
      { label: label.trim(), scopes, ...(password ? { current_password: password } : {}) },
      {
        onSuccess: (created) => {
          setSecret(created.secret)
          setPassword('')
          // The mutation result would otherwise keep a second copy of the secret.
          create.reset()
        },
        onError: (error) => needsPassword(error) && setAskPassword(true),
      },
    )
  }

  const toggle = (scope: KeyScope, on: boolean) => setScopes((held) => (on ? [...new Set([...held, scope])] : held.filter((value) => value !== scope)))

  return (
    // While the key is on screen only "I have copied it" closes the dialog.
    <Dialog open={open} disablePointerDismissal onOpenChange={(next) => !next && secret === null && !create.isPending && close()}>
      <DialogContent className={PILLS} variant="form" showClose={false}>
        {secret !== null ? (
          <>
            <DialogHeader>
              <DialogTitle>Your new key</DialogTitle>
              <DialogDescription>Copy it now. It will not be shown again.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              <TerminalLogCard data-testid="api-key-secret" title="API key" lines={[{ type: 'out', text: secret }]} action={<CopyButton value={secret} className="h-8" />} />
              <UseIt secret={secret} />
            </DialogBody>
            <DialogFooter>
              <Button onClick={close}>I have copied it</Button>
            </DialogFooter>
          </>
        ) : (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (label.trim() && scopes.length > 0 && !create.isPending) submit()
            }}
          >
            <DialogHeader>
              <DialogTitle>Create a key</DialogTitle>
              <DialogDescription>The key acts as this organisation, with only what you allow here.</DialogDescription>
            </DialogHeader>
            <DialogBody className="space-y-4">
              <Input label="Label" value={label} onChange={(event) => setLabel(event.target.value)} maxLength={120} placeholder="Nightly sync" hint="Where the key will be used, so you can tell keys apart." autoComplete="off" />
              <fieldset className="space-y-2">
                <legend className="type-strong mb-2 text-ink">What the key may do</legend>
                {SCOPES.map((scope) => (
                  <Checkbox key={scope.value} label={scope.label} description={scope.description} checked={scopes.includes(scope.value)} onCheckedChange={(on) => toggle(scope.value, on)} />
                ))}
              </fieldset>
              {askPassword ? <Input label="Your password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /> : null}
              {create.isError ? <Problem>{createProblem(create.error)}</Problem> : null}
            </DialogBody>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={close} disabled={create.isPending}>
                Cancel
              </Button>
              <Button type="submit" disabled={!label.trim() || scopes.length === 0 || (askPassword && !password)} loading={create.isPending}>
                Create key
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}

function KeysTable({ keys, names, onRevoke }: { keys: ApiKey[]; names: Map<string, string>; onRevoke: (key: ApiKey) => void }) {
  return (
    <Table density="comfortable" className={TABLE_CARD}>
      <TableHeader>
        <TableRow>
          <TableHead>Label</TableHead>
          <TableHead>Key</TableHead>
          <TableHead className="max-md:hidden">Created by</TableHead>
          <TableHead className="max-sm:hidden">Created</TableHead>
          <TableHead className="max-sm:hidden">Last used</TableHead>
          <TableHead>
            <span className="sr-only">Actions</span>
          </TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {keys.map((key) => (
          <TableRow key={key.id}>
            <TableCell>
              <span className="type-strong block text-ink">{key.label || 'No label'}</span>
              <span className="type-hint block text-ink-2">{scopeWords(key.scopes)}</span>
            </TableCell>
            <TableCell>
              <MonoChip><code>{key.hint}</code></MonoChip>
            </TableCell>
            <TableCell className="text-ink-2 max-md:hidden">{(key.created_by && names.get(key.created_by)) || ''}</TableCell>
            <TableCell className="text-ink-2 max-sm:hidden">{day(key.created_at)}</TableCell>
            <TableCell className="text-ink-2 max-sm:hidden">{key.last_used_at ? day(key.last_used_at) : 'Never'}</TableCell>
            <TableCell className="text-right">
              <Button variant="ghost" size="sm" onClick={() => onRevoke(key)}>
                Revoke
              </Button>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  )
}

/** API keys: create, see and revoke. Admins and owners only. */
export function ApiKeySettings() {
  const { role } = useSession()
  const allowed = atLeast(role, 'admin')
  const keys = useApiKeys(allowed)
  const members = useMembers(allowed)
  const revoke = useRevokeApiKey()
  const [creating, setCreating] = useState(false)
  const [revoking, setRevoking] = useState<ApiKey | null>(null)

  if (!allowed) return <Forbidden />
  const names = new Map(flatMembers(members.data).map((member) => [member.user_id, member.name || member.email]))
  const createButton = (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden="true" />
      Create key
    </Button>
  )

  return (
    <SettingsPage title="API keys" says="Keys let your own code, the command-line tool and the MCP server use Prospektor as this organisation.">
      {keys.isPending ? (
        <RowsSkeleton label="Loading keys" />
      ) : keys.isError ? (
        <QueryError what="Your keys" error={keys.error} retry={() => void keys.refetch()} />
      ) : keys.data.length === 0 ? (
        <div className="space-y-6">
          <p className="say text-ink">No keys yet.</p>
          {createButton}
        </div>
      ) : (
        <div className="space-y-4">
          {createButton}
          <Refreshing active={keys.isRefetching}>
            <KeysTable keys={keys.data} names={names} onRevoke={(key) => { revoke.reset(); setRevoking(key) }} />
          </Refreshing>
        </div>
      )}
      <CreateDialog open={creating} onClose={() => setCreating(false)} />
      <Confirm
        open={revoking !== null}
        onClose={() => setRevoking(null)}
        title={`Revoke ${revoking?.label || 'this key'}?`}
        confirmLabel="Revoke key"
        destructive
        pending={revoke.isPending}
        problem={revoke.isError ? reasonWords(revoke.error) : null}
        onConfirm={() => revoking && revoke.mutate(revoking.id, { onSuccess: () => setRevoking(null) })}
      >
        <p>
          {revoking?.hint} stops working at once. {revoking?.last_used_at ? `It was last used on ${day(revoking.last_used_at)}.` : 'It has never been used.'}
        </p>
      </Confirm>
    </SettingsPage>
  )
}
