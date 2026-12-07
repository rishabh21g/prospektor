'use client'

import { useEffect } from 'react'
import Link from 'next/link'
import { useQueryClient } from '@tanstack/react-query'
import { LinkButton } from '@/components/shell/link-button'
import { QueryError } from '@/components/settings/section'
import { buttonVariants } from '@/components/wensity/button'
import { Progress } from '@/components/wensity/progress'
import { oauthStartHref } from '@/lib/client/integrations'
import { connectionsChanged, useConnection } from '@/lib/client/queries/integrations'
import { useOrgId } from '@/lib/client/queries/search'
import { useSession } from '@/lib/client/queries/session'
import { accountName, callbackErrorWords, toolName } from '@/lib/integrations'
import { atLeast } from '@/lib/settings'
import { mappingHref } from './connection-card'

const LINK = 'inline-flex min-h-9 items-center text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-ink'

const Back = () => (
  <Link href="/app/integrations" className={LINK}>
    Back to Integrations
  </Link>
)

function Connected({ provider, connectionId }: { provider: string; connectionId: string }) {
  const connection = useConnection(connectionId)
  const tool = toolName(provider)
  if (connection.isPending) {
    return (
      <div className="max-w-sm space-y-3 py-8" role="status">
        <p className="say text-ink">Connecting {tool}…</p>
        <Progress indeterminate size="sm" label={`Connecting ${tool}`} />
      </div>
    )
  }
  if (connection.isError) return <QueryError what="The new connection" error={connection.error} retry={() => void connection.refetch()} />
  return (
    <div className="max-w-[560px] space-y-6 py-8">
      <div className="space-y-2">
        <p className="say text-ink" role="status">
          {tool} is connected as {accountName(connection.data)}.
        </p>
        <p className="text-ink-2">Next, open a search or your leads and choose Send. You will see what is about to be sent before anything leaves.</p>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <LinkButton href="/app/searches">Go to your searches</LinkButton>
        <Link href={mappingHref(connection.data.id)} className={LINK}>
          Check the field mapping
        </Link>
        <Back />
      </div>
    </div>
  )
}

/** Where the tool sends the person back to after its consent page. */
export function IntegrationCallback({ provider, connectionId, error }: { provider: string; connectionId: string | null; error: string | null }) {
  const { role } = useSession()
  const client = useQueryClient()
  const orgId = useOrgId()

  // Whatever happened at the tool, the connections on other screens may now be different.
  useEffect(() => {
    void connectionsChanged(client, orgId)
  }, [client, orgId, provider, connectionId, error])

  if (error) {
    // After signing in to the wrong account, the reconnect has to be started again from its own row.
    const again = atLeast(role, 'admin') && error !== 'different_account'
    return (
      <div className="max-w-[560px] space-y-6 py-8">
        <p className="say text-ink" role="alert">
          {callbackErrorWords(error, provider)}
        </p>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          {again ? (
            <a href={oauthStartHref(provider)} className={buttonVariants({})}>
              Try again
            </a>
          ) : null}
          <Back />
        </div>
      </div>
    )
  }
  if (connectionId) return <Connected provider={provider} connectionId={connectionId} />
  return (
    <div className="max-w-[560px] space-y-6 py-8">
      <p className="say text-ink">There is nothing to finish here.</p>
      <Back />
    </div>
  )
}
