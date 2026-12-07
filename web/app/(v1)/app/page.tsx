import type { Metadata } from 'next'
import { SearchForm } from '@/components/app/search-form'

export const metadata: Metadata = { title: 'New search' }

export default function NewSearchPage() {
  return <SearchForm />
}
