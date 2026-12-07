'use client'

import Link from 'next/link'
import { useQuery } from '@tanstack/react-query'
import { Badge } from '@/components/wensity/badge'
import { getLead, listLeads } from '@/lib/client/resources'
import { useOrgId } from '@/lib/client/queries/search'
import { sourceName } from '@/lib/format'
import { GOOGLE_PLACES } from '@/lib/sources'
import type { ExportSelection } from '@/lib/types/api'

/** Whether what is about to leave may hold Google-sourced values: one business exactly, a larger selection by its search, list or filter. */
function useMayHoldGoogle(selection: ExportSelection | null) {
  const orgId = useOrgId()
  const only = selection?.ids?.length === 1 ? selection.ids[0] : null
  // A handful of ticked rows has no filter of its own, so the question is asked of the whole organisation.
  const filter = { ...(selection?.ids ? {} : selection?.filter), list_id: selection?.list_id ?? selection?.filter?.list_id, source: GOOGLE_PLACES }
  const searchId = selection?.ids ? undefined : (selection?.search_id ?? selection?.filter?.search_id ?? undefined)
  return useQuery({
    queryKey: ['holds-source', orgId, GOOGLE_PLACES, only ?? { searchId, filter }],
    queryFn: ({ signal }) =>
      only
        ? getLead(only, signal).then((lead) => lead.sources.some((source) => source.source === GOOGLE_PLACES))
        : listLeads({ searchId, filter, sort: null, limit: 1 }, signal).then((page) => page.data.length > 0),
    enabled: selection !== null && orgId !== null,
    staleTime: 60_000,
  }).data === true
}

/** The "stored at your risk" notice, wherever Google-sourced values are about to be downloaded or sent. */
export function OwnKeyNotice({ selection }: { selection: ExportSelection | null }) {
  if (!useMayHoldGoogle(selection)) return null
  return (
    <div data-testid="own-key-notice" className="space-y-1.5 rounded-control border border-line bg-paper-sunk px-3 py-2">
      <p>
        <Badge variant="warning" size="sm">Stored at your risk</Badge>
      </p>
      <p className="text-ink-2">
        {selection?.ids?.length === 1 ? 'This business has' : 'These businesses may include'} values fetched with your Google Places key, labelled &ldquo;{sourceName(GOOGLE_PLACES)}&rdquo;.
        Google&rsquo;s terms do not permit storing them or passing them on; an owner of your organisation accepted that risk when the key was added.{' '}
        <Link href="/app/settings/sources" className="text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink">
          Data sources
        </Link>
      </p>
    </div>
  )
}
