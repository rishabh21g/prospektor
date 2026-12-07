import type { Metadata } from 'next'
import { SearchView } from '@/components/app/search-view'

export const metadata: Metadata = { title: 'Search' }

export default async function SearchPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  // Keyed so moving between searches starts from a clean slate.
  return <SearchView key={id} id={id} />
}
