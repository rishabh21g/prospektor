import type { Metadata } from 'next'
import { redirect } from 'next/navigation'
import { NewSearch } from '@/components/search/new-search'
import { SkipWelcome } from '@/components/search/skip-welcome'
import { PINE_SCOPE } from '@/components/shell/pine'
import { Wordmark } from '@/components/shell/wordmark'
import { mapTilesUrl } from '@/lib/config'
import { toQuery, type PageSearchParams } from '@/lib/query'
import { draftFromQuery } from '@/lib/search-draft'
import { apiFetch } from '@/lib/server/api'
import type { Page, Search } from '@/lib/types/api'
import { cn } from '@/lib/utils'

export const metadata: Metadata = { title: 'Welcome' }

/* The first-run page: the real new-search form without the shell. It sits beside the (shell)
   group, which is what hides the sidebar; a pine bar (57px, which the form's map allows for) stands in for it. */
export default async function WelcomePage({ searchParams }: { searchParams: Promise<PageSearchParams> }) {
  const query = toQuery(await searchParams)
  const searches = await apiFetch<Page<Search>>('/searches?limit=1')
  // An organisation that has searched already has the full product.
  if (searches.data.length > 0) redirect(`/app/searches/new${query.size ? `?${query}` : ''}`)

  return (
    <main id="main" tabIndex={-1} className="min-h-dvh outline-none">
      <header className={cn(PINE_SCOPE, 'flex h-[57px] items-center justify-between gap-4 border-b border-line px-4 sm:px-6')}>
        <Wordmark className="tracking-[-0.03em]" />
        <div className="flex items-center gap-4">
          <span className="eyebrow text-stone max-sm:hidden">Your first search</span>
          <SkipWelcome />
        </div>
      </header>
      <h1 className="sr-only">Your first search</h1>
      <NewSearch initial={draftFromQuery(query)} limitGiven={query.has('n')} tilesUrl={mapTilesUrl()} welcome />
    </main>
  )
}
