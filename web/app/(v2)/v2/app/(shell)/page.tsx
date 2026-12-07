import type { Metadata } from 'next'
import { cookies } from 'next/headers'
import { redirect } from 'next/navigation'
import { StarterSearches } from '@/components/onboarding/starter-searches'
import { HomeBlocks } from '@/components/search/search-list'
import { WELCOME_COOKIE } from '@/components/search/skip-welcome'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Empty, NewSearchButton } from '@/components/shell/states'
import { apiFetch } from '@/lib/server/api'
import type { Page, Search } from '@/lib/types/api'

export const metadata: Metadata = { title: 'Home' }

/* Home answers "where was I, and what is next". An organisation with no searches is sent to the
   first-run page from here, not from the layout, which also wraps that page. */
export default async function HomePage() {
  const [{ data }, jar] = await Promise.all([apiFetch<Page<Search>>('/searches?limit=6'), cookies()])
  if (data.length === 0 && jar.get(WELCOME_COOKIE)?.value !== 'skipped') redirect('/app/welcome')
  return (
    <>
      <PageHeader eyebrow="Home" title="Find your next customers." accent="customers" sticky action={data.length > 0 ? <NewSearchButton /> : undefined} />
      <PageBody wide>
        {data.length === 0 ? (
          <Empty
            says="Find your first list of local businesses."
            action={<NewSearchButton />}
            footer={<StarterSearches className="border-t border-line pt-5" />}
          />
        ) : (
          <HomeBlocks initial={data} />
        )}
      </PageBody>
    </>
  )
}
