import type { Metadata } from 'next'
import { redirect } from 'next/navigation'
import { SessionProvider } from '@/components/shell/session-provider'
import { readCredits, readMeta, readSession } from '@/lib/server/api'

export const metadata: Metadata = {
  title: { default: 'Prospektor', template: '%s · Prospektor' },
}

/* The real session check (docs/12-lld/web.md §5.2). The edge check only saw that a cookie
   exists; this asks the backend. Everything under /app renders with a known user and role. */
export default async function AppLayout({ children }: { children: React.ReactNode }) {
  const session = await readSession()
  if (!session) redirect('/login')
  const [meta, credits] = await Promise.all([readMeta(), session.org ? readCredits() : null])
  return <SessionProvider seed={{ session, meta, credits }}>{children}</SessionProvider>
}
