import type { Metadata } from 'next'
import { IntegrationCallback } from '@/components/integrations/callback'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { toQuery, type PageSearchParams } from '@/lib/query'

export const metadata: Metadata = { title: 'Integrations' }

type Props = { params: Promise<{ provider: string }>; searchParams: Promise<PageSearchParams> }

/* Where the API's OAuth callback sends the browser: `connection_id` when it worked, `error` when not. */
export default async function IntegrationCallbackPage({ params, searchParams }: Props) {
  const [{ provider }, query] = await Promise.all([params, searchParams.then(toQuery)])
  return (
    <>
      <PageHeader title="Integrations" />
      <PageBody>
        <IntegrationCallback provider={provider} connectionId={query.get('connection_id')} error={query.get('error')} />
      </PageBody>
    </>
  )
}
