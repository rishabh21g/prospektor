'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import Link from 'next/link'
import { Confirm } from '@/components/settings/confirm'
import { MonoChip, Panel, StatusPill, type Tone } from '@/components/settings/look'
import { Problem, useActionFailed } from '@/components/settings/section'
import { Alert } from '@/components/wensity/alert'
import { Button, buttonVariants } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { Select } from '@/components/wensity/select'
import { oauthStartHref } from '@/lib/client/integrations'
import { useDisconnect, useTestConnection, useUpdateConnection } from '@/lib/client/queries/integrations'
import { day } from '@/lib/format'
import {
  accountName,
  connectionProblem,
  connectionStatusWords,
  contactPolicies,
  pastesUrl,
  toolName,
  webhookUse,
  webhookUseWords,
} from '@/lib/integrations'
import { reasonWords } from '@/lib/settings'
import type { Connection, ConnectionTest, ContactPolicy } from '@/lib/types/integrations'
import { cn } from '@/lib/utils'
import { ApolloPlanChoice } from './apollo-plan'
import { ConnectWebhook } from './connect-webhook'
import { ProviderIcon } from './provider-icon'

export const mappingHref = (connectionId: string) => `/app/integrations/connections/${encodeURIComponent(connectionId)}`

const STATUS_TONE: Record<Connection['status'], Tone> = { active: 'verified', needs_reauth: 'caution', disconnected: 'neutral' }

function RenameDialog({ connection, onClose }: { connection: Connection; onClose: () => void }) {
  const update = useUpdateConnection(connection.id)
  const [label, setLabel] = useState(connection.label)
  const [problem, setProblem] = useState<string | null>(null)
  const ready = label.trim().length > 0 && label.trim().length <= 120 && label.trim() !== connection.label

  return (
    <Dialog open onOpenChange={(open) => !open && !update.isPending && onClose()}>
      <DialogContent className={PILLS} variant="form" showClose={false}>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            if (!ready || update.isPending) return
            setProblem(null)
            update.mutate({ label: label.trim() }, { onSuccess: onClose, onError: (error) => setProblem(reasonWords(error)) })
          }}
        >
          <DialogHeader>
            <DialogTitle>Rename this connection</DialogTitle>
            <DialogDescription>The name is only used in Prospektor. Nothing changes in {toolName(connection.provider)}.</DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-4">
            <Input label="Name" value={label} onChange={(event) => setLabel(event.target.value)} maxLength={120} autoComplete="off" autoFocus />
            <Problem>{problem}</Problem>
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={update.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={!ready} loading={update.isPending}>
              Save
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function WhatGetsSent({ connection, admin }: { connection: Connection; admin: boolean }) {
  const update = useUpdateConnection(connection.id)
  const failed = useActionFailed()
  const { options, value: policy } = contactPolicies(connection)
  const words = options.find((entry) => entry.value === policy)!
  if (!admin) {
    return (
      <p className="text-ink-2">
        <span className="text-ink">{words.label}.</span> {words.description}
      </p>
    )
  }
  return (
    <Select
      label="What gets sent"
      options={options.map(({ value, label, description }) => ({ value, label, description }))}
      value={policy}
      onValueChange={(value) =>
        value !== policy && update.mutate({ settings: { contact_policy: value as ContactPolicy } }, { onError: (error) => failed('The choice was not saved.', error) })
      }
      hint={words.description}
      disabled={update.isPending}
      fullWidth={false}
      triggerClassName="sm:w-72"
    />
  )
}

/** One connection: who it is, whether it works, and what an admin can do to it. */
export function ConnectionCard({ connection, admin }: { connection: Connection; admin: boolean }) {
  const test = useTestConnection(connection.id)
  const disconnect = useDisconnect(connection.id)
  const [renaming, setRenaming] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [pasting, setPasting] = useState(false)
  const webhook = pastesUrl(connection)
  const use = webhookUse(connection)
  const [problem, setProblem] = useState<string | null>(null)
  const [tested, setTested] = useState<ConnectionTest | { ok: false; message: string } | null>(null)
  const tool = toolName(connection.provider)
  const account = accountName(connection)
  const broken = connectionProblem(connection)

  return (
    <Panel as="li" className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
        <div className="flex min-w-0 items-start gap-3">
          <span className="grid size-9 shrink-0 place-items-center rounded-control border border-line bg-paper text-ink">
            <ProviderIcon provider={connection.provider} className="size-[1.125rem]" />
          </span>
          <div className="min-w-0">
            <p className="truncate font-display text-lg leading-6 tracking-[-0.02em] text-ink">{connection.label}</p>
            <p className="text-ink-2">
              {tool}
              {webhook ? null : account !== connection.label ? `, account ${account}` : connection.external_account_id ? `, account ${connection.external_account_id}` : ''}
            </p>
            {webhook && connection.credentials_hint ? <MonoChip className="mt-1.5">webhook URL ending {connection.credentials_hint}</MonoChip> : null}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <StatusPill tone={STATUS_TONE[connection.status]}>{connectionStatusWords(connection.status)}</StatusPill>
          <span className="tabular font-mono text-[11px] uppercase tracking-[0.08em] text-ink-3">{connection.last_used_at ? `Last used ${day(connection.last_used_at)}` : 'Not used yet'}</span>
        </div>
      </div>

      {broken ? (
        <Alert
          variant="warning"
          density="compact"
          className="motion-safe:animate-none"
          title={broken}
          action={
            !admin ? undefined : webhook ? (
              <Button variant="outline" size="sm" onClick={() => setPasting(true)}>
                Paste a new URL
              </Button>
            ) : (
              <a href={oauthStartHref(connection.provider, connection.id)} className={buttonVariants({ variant: 'outline', size: 'sm' })}>
                Reconnect
              </a>
            )
          }
        />
      ) : null}

      <WhatGetsSent connection={connection} admin={admin} />
      {connection.provider === 'apollo' ? <ApolloPlanChoice connection={connection} admin={admin} /> : null}

      {use ? (
        <p role={use.warn ? 'status' : undefined} className={cn('tabular', use.full ? 'text-danger' : use.warn ? 'text-caution' : 'text-ink-2')}>
          {webhookUseWords(use, connection.provider)}
        </p>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <Link href={mappingHref(connection.id)} className={buttonVariants({ variant: 'outline', size: 'sm' })}>
          {admin ? 'Field mapping' : 'See field mapping'}
        </Link>
        {admin ? (
          <>
            <Button
              variant="outline"
              size="sm"
              loading={test.isPending}
              onClick={() => {
                setTested(null)
                test.mutate(undefined, { onSuccess: setTested, onError: (error) => setTested({ ok: false, message: reasonWords(error) }) })
              }}
            >
              Test
            </Button>
            {webhook && !broken ? (
              <Button variant="ghost" size="sm" onClick={() => setPasting(true)}>
                New webhook URL
              </Button>
            ) : null}
            <Button variant="ghost" size="sm" onClick={() => setRenaming(true)}>
              Rename
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                setProblem(null)
                setConfirming(true)
              }}
            >
              Disconnect
            </Button>
          </>
        ) : null}
        {tested ? (
          <span role="status" className={tested.ok ? 'text-verified' : 'text-danger'}>
            {!tested.ok
              ? tested.message
              : webhook
                ? // Checking a webhook for real would use one of its rows, so only the address is checked.
                  `The address is a ${tool} webhook address. No row was sent.`
                : `${tool} answered. The connection works.`}
          </span>
        ) : null}
      </div>

      {renaming ? <RenameDialog connection={connection} onClose={() => setRenaming(false)} /> : null}
      {pasting ? <ConnectWebhook provider={connection.provider} connection={connection} onClose={() => setPasting(false)} /> : null}
      <Confirm
        open={confirming}
        onClose={() => setConfirming(false)}
        title={`Disconnect ${connection.label}?`}
        confirmLabel="Disconnect"
        destructive
        pending={disconnect.isPending}
        problem={problem}
        onConfirm={() => disconnect.mutate(undefined, { onSuccess: () => setConfirming(false), onError: (error) => setProblem(reasonWords(error)) })}
      >
        <div className="space-y-2">
          <p>
            Prospektor deletes its sign-in to {tool}, this connection&apos;s field mapping, and its record of which {tool} record belongs to which business. A later send
            cannot tell what was sent before.
          </p>
          <p>Nothing is deleted in {tool}, and the history of past sends stays here.</p>
          {connection.provider === 'apollo' ? (
            <p>Apollo has no way for Prospektor to withdraw its own access: remove Prospektor from the connected apps in your Apollo settings as well.</p>
          ) : null}
        </div>
      </Confirm>
    </Panel>
  )
}
