import type { Metadata } from 'next'
import { UsageDashboard } from '@/components/usage/usage-dashboard'
import { supportEmail } from '@/lib/config'

export const metadata: Metadata = { title: 'Usage and credits' }

export default function UsagePage() {
  return <UsageDashboard supportEmail={supportEmail()} />
}
