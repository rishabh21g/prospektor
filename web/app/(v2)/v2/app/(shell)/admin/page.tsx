import type { Metadata } from 'next'
import { notFound } from 'next/navigation'
import { AdminSection } from '@/components/admin/admin-section'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { readSession } from '@/lib/server/api'

export const metadata: Metadata = { title: 'Admin' }

/* For the deployment's operators. Anyone else sees the shell's "not found", as
   they would for an address that does not exist; the API refuses them in the same way. */
export default async function AdminPage() {
  const session = await readSession()
  if (!session?.is_platform_admin) notFound()
  return (
    <>
      <PageHeader title="Admin" context="Every user and organisation on this deployment." />
      <PageBody>
        <AdminSection />
      </PageBody>
    </>
  )
}
