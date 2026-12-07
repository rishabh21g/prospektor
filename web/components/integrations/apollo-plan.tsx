'use client'

import { useActionFailed } from '@/components/settings/section'
import { Select } from '@/components/wensity/select'
import { apolloPlanHint, apolloPlanOf, apolloPlanOptions, type ApolloPlan } from '@/lib/apollo'
import { useUpdateConnection } from '@/lib/client/queries/integrations'
import type { Connection } from '@/lib/types/integrations'

/** Which Apollo plan the account is on: Apollo does not say, and it sets how fast a send may go. */
export function ApolloPlanChoice({ connection, admin }: { connection: Connection; admin: boolean }) {
  const update = useUpdateConnection(connection.id)
  const failed = useActionFailed()
  const plan = apolloPlanOf(connection)
  if (!admin) return <p className="text-ink-2">{apolloPlanHint(plan)}</p>
  return (
    <Select
      label="Your Apollo plan"
      options={apolloPlanOptions()}
      value={plan}
      onValueChange={(value) =>
        value !== plan && update.mutate({ settings: { plan: value as ApolloPlan } }, { onError: (error) => failed('The plan was not saved.', error) })
      }
      hint={apolloPlanHint(plan)}
      disabled={update.isPending}
      fullWidth={false}
      triggerClassName="sm:w-72"
    />
  )
}
