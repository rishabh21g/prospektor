import type { Metadata } from 'next'
import { notFound } from 'next/navigation'
import { SearchView } from '@/components/search/search-view'
import { ApiError } from '@/lib/api-error'
import { mapTilesUrl } from '@/lib/config'
import { leadsQuery, viewFromQuery, viewKey } from '@/lib/filters'
import { toQuery, type PageSearchParams } from '@/lib/query'
import { apiFetch } from '@/lib/server/api'
import type { LeadsPage, Search } from '@/lib/types/api'

export const metadata: Metadata = { title: 'Search' }

type Props = { params: Promise<{ id: string }>; searchParams: Promise<PageSearchParams> }

/* The search and its first rows are read together for the first paint, then handed to the
   client cache. Rows may not exist yet (queued, or still discovering): that is not an error. */
export default async function SearchPage({ params, searchParams }: Props) {
  const [{ id }, query] = await Promise.all([params, searchParams.then(toQuery)])
  const view = viewFromQuery(query)
  const path = `/searches/${encodeURIComponent(id)}`
  const [search, leads] = await Promise.allSettled([
    apiFetch<Search>(path),
    apiFetch<LeadsPage>(`${path}/leads${leadsQuery({ ...view, limit: 200 })}`),
  ])
  if (search.status === 'rejected') {
    if (search.reason instanceof ApiError && search.reason.status === 404) notFound()
    throw search.reason
  }
  const initialLeads = leads.status === 'fulfilled' ? { page: leads.value, viewKey: viewKey(view) } : undefined
  return <SearchView initial={search.value} initialLeads={initialLeads} tilesUrl={mapTilesUrl()} />
}
