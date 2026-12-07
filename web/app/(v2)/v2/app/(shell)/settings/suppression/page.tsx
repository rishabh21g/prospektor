import type { Metadata } from 'next'
import { SuppressionSettings } from '@/components/settings/suppression'

export const metadata: Metadata = { title: 'Suppression list' }

export default function SuppressionPage() {
  return <SuppressionSettings />
}
