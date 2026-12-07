import type { Metadata } from 'next'
import { AllLeads } from '@/components/leads/all-leads'
import { PageHeader } from '@/components/shell/page-header'
import { NewSearchButton } from '@/components/shell/states'
import { leadsQuery, viewFromQuery, viewKey } from '@/lib/filters'
import { toQuery, type PageSearchParams } from '@/lib/query'
import { apiFetch } from '@/lib/server/api'
import type { LeadsPage } from '@/lib/types/api'

export const metadata: Metadata = { title: 'Leads' }

export default async function LeadsPage({ searchParams }: { searchParams: Promise<PageSearchParams> }) {
  const view = viewFromQuery(toQuery(await searchParams))
  const page = await apiFetch<LeadsPage>(`/leads${leadsQuery({ ...view, limit: 200 })}`)
  return (
    <>
      <PageHeader title="Leads" context="Every business you have found, across all searches." />
      <div className="pt-6">
        <AllLeads initial={{ page, viewKey: viewKey(view) }} emptyAction={<NewSearchButton />} />
      </div>
    </>
  )
}
