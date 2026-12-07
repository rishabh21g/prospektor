import type { Metadata } from 'next'
import { History } from '@/components/app/history'

export const metadata: Metadata = { title: 'Searches' }

export default function SearchesPage() {
  return <History />
}
