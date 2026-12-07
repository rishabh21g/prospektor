import type { Metadata } from 'next'
import { LeadPage } from '@/components/leads/lead-page'
import { LinkButton } from '@/components/shell/link-button'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Empty } from '@/components/shell/states'
import { ApiError } from '@/lib/api-error'
import { apiFetch } from '@/lib/server/api'
import type { LeadDetail } from '@/lib/types/api'

export const metadata: Metadata = { title: 'Business' }

export default async function LeadRoute({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params
  let lead: LeadDetail | null = null
  try {
    lead = await apiFetch<LeadDetail>(`/leads/${encodeURIComponent(id)}`)
  } catch (error) {
    // Left out, deleted, or another organisation's: all look the same, by design of the API.
    if (!(error instanceof ApiError && error.status === 404)) throw error
  }
  return (
    <>
      <PageHeader title="Business" back={lead ? { href: `/app/searches/${lead.search_id}`, label: 'The search that found it' } : { href: '/app/leads', label: 'Leads' }} />
      <PageBody>
        {lead ? (
          <div className="max-w-[520px]">
            <LeadPage lead={lead} />
          </div>
        ) : (
          <Empty says="This business is not available." action={<LinkButton href="/app/leads">See all leads</LinkButton>} />
        )}
      </PageBody>
    </>
  )
}
