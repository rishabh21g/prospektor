import type { Metadata } from 'next'
import { NewSearch } from '@/components/search/new-search'
import { PageHeader } from '@/components/shell/page-header'
import { mapTilesUrl } from '@/lib/config'
import { toQuery, type PageSearchParams } from '@/lib/query'
import { draftFromQuery } from '@/lib/search-draft'

export const metadata: Metadata = { title: 'New search' }

export default async function NewSearchPage({ searchParams }: { searchParams: Promise<PageSearchParams> }) {
  const query = toQuery(await searchParams)
  return (
    // One screen tall from 1024px, so the header stays put and only the questions scroll.
    <div className="flex flex-col lg:h-dvh">
      <PageHeader eyebrow="Searches" title="New search" />
      <NewSearch initial={draftFromQuery(query)} limitGiven={query.has('n')} tilesUrl={mapTilesUrl()} />
    </div>
  )
}
