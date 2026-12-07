import type { Metadata } from 'next'
import { AttributionPage } from '@/components/landing/attribution-page'

export const metadata: Metadata = { title: 'Data attribution' }

/* The credits the data licences ask for (compliance.md N7). Public and static; linked from the
   landing footer and from Settings → Data sources, and from nowhere else. */
export default function AttributionsPage() {
  return <AttributionPage />
}
