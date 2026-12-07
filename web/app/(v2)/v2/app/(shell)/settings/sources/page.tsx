import type { Metadata } from 'next'
import { SourceSettings } from '@/components/settings/sources'

export const metadata: Metadata = { title: 'Data sources' }

export default function SourcesPage() {
  return <SourceSettings />
}
