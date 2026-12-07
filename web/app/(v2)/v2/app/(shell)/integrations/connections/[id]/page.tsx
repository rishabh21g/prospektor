import type { Metadata } from 'next'
import { MappingEditor } from '@/components/integrations/mapping-editor'

export const metadata: Metadata = { title: 'Field mapping' }

export default async function ConnectionMappingPage({ params }: { params: Promise<{ id: string }> }) {
  return <MappingEditor connectionId={(await params).id} />
}
