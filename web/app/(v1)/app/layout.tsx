import type { Metadata } from 'next'
import { AppShell } from '@/components/app/app-shell'

export const metadata: Metadata = {
  title: { default: 'Prospektor app', template: '%s | Prospektor' },
  description: 'Run a lead search, watch it progress and work with the results.',
  robots: { index: false },
}

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return <AppShell>{children}</AppShell>
}
