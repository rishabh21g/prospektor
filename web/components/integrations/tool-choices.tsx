'use client'

import Link from 'next/link'
import { useConnections, useProviders } from '@/lib/client/queries/integrations'
import { sendLabel, toolName } from '@/lib/integrations'
import { Eyebrow, StatusPill } from '@/components/settings/look'
import type { Connection } from '@/lib/types/integrations'
import { Button, buttonVariants } from '@/components/wensity/button'
import { ProviderIcon } from './provider-icon'

/* Each choice is a Wensity outline button drawn as a small provider row; hover draws the flag border, as rows do. */
const ROW = 'h-auto min-h-11 w-full justify-start gap-3 whitespace-normal rounded-[10px] border-line bg-paper-raised px-3 py-2 text-left font-normal text-ink shadow-none hover:border-flag hover:bg-flag/[0.05]'
const MARK = 'grid size-7 shrink-0 place-items-center rounded-control border border-line bg-paper'

/**
 * "Or send to a tool" in the send dialog: each connected tool, then the tools on
 * offer that are not connected. Nothing at all when this server offers no tool: a download still works.
 */
export function ToolChoices({ open, onChoose }: { open: boolean; onChoose: (connection: Connection) => void }) {
  const providers = useProviders(open)
  const connections = useConnections(open)
  if (!providers.data || !connections.data) {
    // Holds the section's place while the two lists load, so the dialog does not grow under the pointer.
    if (!providers.isLoading && !connections.isLoading) return null
    return (
      <div role="status" aria-label="Loading your tools" className="appear-late space-y-2 border-t border-line pt-4">
        <div className="h-3 w-32 rounded-full bg-paper-sunk" />
        <div className="h-11 w-full rounded-control bg-paper-sunk" />
      </div>
    )
  }

  const held = connections.data.filter((connection) => connection.status !== 'disconnected')
  const ready = held.filter((connection) => connection.status === 'active')
  const broken = held.filter((connection) => connection.status === 'needs_reauth')
  const unconnected = providers.data.filter((provider) => !held.some((connection) => connection.provider === provider.name))
  if (held.length === 0 && unconnected.length === 0) return null

  const several = (connection: Connection) => ready.filter((other) => other.provider === connection.provider).length > 1

  return (
    <div className="space-y-2 border-t border-line pt-4">
      <Eyebrow>Or send to a tool</Eyebrow>
      <ul className="space-y-1.5">
        {ready.map((connection) => (
          <li key={connection.id}>
            <Button variant="outline" onClick={() => onChoose(connection)} className={ROW}>
              <span className={MARK}>
                <ProviderIcon provider={connection.provider} />
              </span>
              <span className="min-w-0 flex-1">{sendLabel(connection, several(connection))}</span>
              <StatusPill tone="verified">Connected</StatusPill>
            </Button>
          </li>
        ))}
        {broken.map((connection) => (
          <li key={connection.id}>
            <Link href="/app/integrations" className={buttonVariants({ variant: 'outline', className: ROW })}>
              <span className={MARK}>
                <ProviderIcon provider={connection.provider} />
              </span>
              <span className="min-w-0 flex-1 text-ink-2">
                {toolName(connection.provider)} ({connection.label}) needs reconnecting before it can be sent to…
              </span>
              <StatusPill tone="caution">Reconnect</StatusPill>
            </Link>
          </li>
        ))}
        {unconnected.map((provider) => (
          <li key={provider.name}>
            <Link href="/app/integrations" className={buttonVariants({ variant: 'outline', className: ROW })}>
              <span className={MARK}>
                <ProviderIcon provider={provider.name} />
              </span>
              <span className="min-w-0 flex-1 text-ink-2">Connect {provider.label}…</span>
              <StatusPill tone="neutral">Not connected</StatusPill>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  )
}
