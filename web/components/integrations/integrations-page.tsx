'use client'

import { useState } from 'react'
import Link from 'next/link'
import { Eyebrow, Panel, LINK, PILLS, StatusPill, type Tone } from '@/components/settings/look'
import { AdminsOnly, QueryError, RowsSkeleton } from '@/components/settings/section'
import { Empty } from '@/components/shell/states'
import { Button, buttonVariants } from '@/components/wensity/button'
import { oauthStartHref } from '@/lib/client/integrations'
import { useConnections, useProviders } from '@/lib/client/queries/integrations'
import { useSession } from '@/lib/client/queries/session'
import { accountName, pastesUrl } from '@/lib/integrations'
import { atLeast } from '@/lib/settings'
import type { Connection, Provider } from '@/lib/types/integrations'
import { cn } from '@/lib/utils'
import { ConnectionCard } from './connection-card'
import { ConnectWebhook } from './connect-webhook'
import { ProviderIcon } from './provider-icon'
import { RunsTable } from './runs-table'


const SAYS: Record<string, string> = {
  hubspot: 'Each business becomes a company, and its email addresses become contacts. Sending the same business twice updates it; it is never duplicated.',
  apollo:
    'Each business becomes an account, and its best email address becomes a contact on it. Apollo keeps one account for a website, so branches that share one become a single account. A record Apollo already has is left as it is.',
  clay: 'Each business becomes a row in a Clay table, with a column for each field. A business is sent to a table once: Clay only adds rows, it does not update them.',
  webhook:
    'Each business is posted as one signed JSON object to a URL you choose: a Zapier Catch Hook, an n8n Webhook node, a Make custom webhook, or a service of your own. A business whose details have not changed is not posted again.',
}

const ASKS: Record<string, string> = {
  hubspot: 'You approve it on HubSpot’s own page. Prospektor will be able to create and update companies and contacts there.',
  apollo:
    'You approve it on Apollo’s own page. You need to be an Apollo admin, or have the permission “Can authorize third-party apps/integrations via OAuth”. Prospektor will be able to create accounts and contacts there; it cannot change or read the ones you have.',
  clay: 'You paste the webhook URL of one table. Prospektor can add rows to that table and can read nothing in Clay. Your Clay plan must include webhooks.',
  webhook: 'You paste the URL, and optionally a signing secret: with one, each request carries a signature your receiver can check. Prospektor only posts to it; it reads nothing back.',
}

function status(connections: Connection[]): { words: string; tone: Tone } {
  if (connections.length === 0) return { words: 'Not connected', tone: 'neutral' }
  if (connections.every((connection) => connection.status === 'needs_reauth')) return { words: 'Needs reconnecting', tone: 'caution' }
  const working = connections.filter((connection) => connection.status === 'active')
  return { words: working.length === 1 ? `Connected as ${accountName(working[0])}` : `${working.length} accounts connected`, tone: 'verified' }
}

/** One tool on offer, as a card: its mark, its state, what a send does there, and the way to connect it. */
function ProviderCard({ provider, connections, admin }: { provider: Provider; connections: Connection[]; admin: boolean }) {
  const [pasting, setPasting] = useState(false)
  const state = status(connections)
  return (
    <Panel as="li" className="flex h-full min-w-0 flex-col gap-4">
      <div className="flex items-start gap-3">
        <span className="grid size-10 shrink-0 place-items-center rounded-control border border-line bg-paper text-ink">
          <ProviderIcon provider={provider.name} className="size-5" />
        </span>
        <div className="min-w-0 space-y-1.5">
          <h3 className="font-display text-lg leading-6 tracking-[-0.02em] text-ink">{provider.label}</h3>
          <StatusPill tone={state.tone} className="max-w-full">
            <span className="truncate">{state.words}</span>
          </StatusPill>
        </div>
      </div>
      <div className="space-y-2">
        {SAYS[provider.name] ? <p className="text-ink-2">{SAYS[provider.name]}</p> : null}
        {admin && ASKS[provider.name] ? <p className="type-hint text-ink-3">{ASKS[provider.name]}</p> : null}
      </div>
      {admin && pastesUrl(provider) ? (
        // One connection is one table, so an organisation may connect several.
        <Button variant={connections.length > 0 ? 'outline' : 'default'} className="mt-auto self-start" onClick={() => setPasting(true)}>
          {connections.length > 0 ? (provider.name === 'webhook' ? 'Add another webhook' : 'Connect another table') : provider.name === 'webhook' ? 'Add a webhook' : `Connect ${provider.label}`}
        </Button>
      ) : admin ? (
        // A full-page navigation: the API answers with a redirect to the tool's consent page.
        <a href={oauthStartHref(provider.name)} className={buttonVariants({ variant: connections.length > 0 ? 'outline' : 'default', className: 'mt-auto self-start' })}>
          {connections.length > 0 ? 'Connect another account' : `Connect ${provider.label}`}
        </a>
      ) : null}
      {pasting ? <ConnectWebhook provider={provider.name} onClose={() => setPasting(false)} /> : null}
    </Panel>
  )
}

function Heading({ id, eyebrow, hint, children }: { id: string; eyebrow: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1">
      <Eyebrow>{eyebrow}</Eyebrow>
      <h2 id={id} className="font-display text-[1.375rem] leading-7 tracking-[-0.03em] text-ink">
        {children}
      </h2>
      {hint ? <p className="text-ink-2">{hint}</p> : null}
    </div>
  )
}

/** Integrations: the tools on offer, the organisation's connections, and what was sent. */
export function Integrations() {
  const { role } = useSession()
  const admin = atLeast(role, 'admin')
  const providers = useProviders()
  const connections = useConnections()

  if (providers.isPending || connections.isPending) return <RowsSkeleton label="Loading integrations" />
  if (providers.isError) return <QueryError what="The list of tools" error={providers.error} retry={() => void providers.refetch()} />
  if (connections.isError) return <QueryError what="Your connections" error={connections.error} retry={() => void connections.refetch()} />

  if (providers.data.length === 0) {
    return (
      <Empty
        says="No tool is set up on this server yet. Until one is, download a CSV from any search."
        action={
          <Link href="/app/searches" className={LINK}>
            Go to your searches
          </Link>
        }
      />
    )
  }

  const shown = connections.data.filter((connection) => connection.status !== 'disconnected')

  return (
    <div className={cn('max-w-[1040px] space-y-10', PILLS)}>
      {!admin ? <AdminsOnly what="connect a tool or change a connection" /> : null}

      <section aria-labelledby="tools" className="space-y-4">
        <Heading id="tools" eyebrow="Tools">
          Send businesses to
        </Heading>
        <ul className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {providers.data.map((provider) => (
            <ProviderCard key={provider.name} provider={provider} connections={shown.filter((connection) => connection.provider === provider.name)} admin={admin} />
          ))}
        </ul>
      </section>

      {shown.length > 0 ? (
        <section aria-labelledby="connections" className="space-y-4">
          <Heading id="connections" eyebrow="Connected" hint="To send, open a search or your leads and choose Send.">
            Connections
          </Heading>
          <ul className="space-y-3">
            {shown.map((connection) => (
              <ConnectionCard key={connection.id} connection={connection} admin={admin} />
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-labelledby="sends" className="space-y-4">
        <Heading id="sends" eyebrow="History">
          Recent sends
        </Heading>
        <RunsTable connections={shown} />
      </section>

      <p className="text-ink-2">
        You can always download a CSV from any search, or use{' '}
        {admin ? (
          <Link href="/app/settings/api-keys" className={LINK}>
            the API
          </Link>
        ) : (
          'the API'
        )}
        .
      </p>
    </div>
  )
}
