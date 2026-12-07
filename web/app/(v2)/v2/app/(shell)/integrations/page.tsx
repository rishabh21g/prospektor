import type { Metadata } from 'next'
import { Integrations } from '@/components/integrations/integrations-page'
import { PageBody, PageHeader } from '@/components/shell/page-header'

export const metadata: Metadata = { title: 'Integrations' }

export default function IntegrationsPage() {
  return (
    <>
      <PageHeader title="Integrations" />
      <PageBody>
        <Integrations />
      </PageBody>
    </>
  )
}
