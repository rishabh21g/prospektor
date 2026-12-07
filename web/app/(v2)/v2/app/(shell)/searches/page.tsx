import type { Metadata } from 'next'
import { SearchHistory } from '@/components/search/search-list'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Empty, NewSearchButton } from '@/components/shell/states'
import { apiFetch } from '@/lib/server/api'
import type { Page, Search } from '@/lib/types/api'

export const metadata: Metadata = { title: 'Searches' }

export default async function SearchesPage() {
  const page = await apiFetch<Page<Search>>('/searches?limit=50')
  const { data } = page
  return (
    <>
      <PageHeader eyebrow="Workspace" title="Searches" sticky action={data.length > 0 ? <NewSearchButton /> : undefined} />
      <PageBody wide>{data.length === 0 ? <Empty says="No searches yet." action={<NewSearchButton />} /> : <SearchHistory initial={page} />}</PageBody>
    </>
  )
}
