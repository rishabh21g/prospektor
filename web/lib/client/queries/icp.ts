'use client'

/* "Start from your website": one job that reads a site and says who it sells to. Started once
   per URL (one idempotency key per body), then read every 1.5s until it is done or failed. */

import { useMemo } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { ApiError } from '@/lib/api-error'
import { getIcpJob, startIcpFromSite } from '@/lib/client/resources'
import { keyedSender } from '@/lib/idempotency'
import type { IcpJob } from '@/lib/types/api'
import { useOrgId } from './search'

export const ICP_POLL_MS = 1500

export const icpFinished = (job: Pick<IcpJob, 'status'> | undefined) => job?.status === 'done' || job?.status === 'failed'

const refused = (error: unknown) => error instanceof ApiError && error.status < 500

export function useStartIcp() {
  const send = useMemo(() => keyedSender((url: string, key: string) => startIcpFromSite(url, key), refused), [])
  return useMutation({ mutationFn: send })
}

/** The job as it is now; polls while it is queued or running, and stops on a 404 (unknown or expired). */
export function useIcpJob(id: string | null, initial?: IcpJob) {
  const orgId = useOrgId()
  return useQuery({
    queryKey: ['icp-job', orgId, id],
    queryFn: ({ signal }) => getIcpJob(id!, signal),
    enabled: id !== null,
    initialData: initial && initial.id === id ? initial : undefined,
    refetchInterval: (query) => (icpFinished(query.state.data) || query.state.error ? false : ICP_POLL_MS),
    retry: (failures, error) => !(error instanceof ApiError && error.status === 404) && failures < 2,
  })
}

/** A failed job's reason as one plain sentence. */
export function icpFailure(error: IcpJob['error']): string {
  switch (error) {
    case 'robots':
      return "The site's robots.txt asks not to be read, so Prospektor left it alone."
    case 'blocked':
      return 'The site would not let Prospektor read it. Try another address, or fill the form by hand.'
    case 'model_refused':
      return 'The model would not describe this site. Fill the form by hand, or try another address.'
    default:
      return 'Something went wrong reading the site. Try again in a moment.'
  }
}

/** Why the job could not start, from the API's refusal. */
export function icpStartError(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 422) return error.fields.url ?? (typeof error.details.url === 'string' ? error.details.url : 'That is not a public website address. Check it and try again.')
    if (error.status === 503) return 'Reading websites is not available right now. Skip this step and fill the form by hand.'
    if (error.status === 403) return 'Only members who can start searches can read a website here.'
    return error.message
  }
  return 'Prospektor could not be reached. Check your connection and try again.'
}
