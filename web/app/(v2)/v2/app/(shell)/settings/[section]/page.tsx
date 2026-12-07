import type { Metadata } from 'next'
import { notFound } from 'next/navigation'
import { SETTINGS_NAV } from '@/components/shell/nav'

/* The fallback for a settings entry with no page of its own. A real settings/<slug>/page.tsx
   takes precedence over this dynamic segment; every entry has one today. */
const SAYS: Record<string, string> = {}

type Props = { params: Promise<{ section: string }> }

const find = (slug: string) => SETTINGS_NAV.find((item) => item.slug === slug)

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const item = find((await params).section)
  return item ? { title: item.label } : {}
}

export default async function PendingSettingsPage({ params }: Props) {
  const item = find((await params).section)
  if (!item) notFound()
  return (
    <section aria-labelledby="settings-section" className="space-y-4">
      <h2 id="settings-section" className="type-strong text-ink">
        {item.label}
      </h2>
      <p className="say text-ink">{SAYS[item.slug] ?? 'This page is being built.'}</p>
    </section>
  )
}
