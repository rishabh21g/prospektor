import type { Metadata } from 'next'
import { PageHeader } from '@/components/shell/page-header'
import { SettingsNav } from '@/components/settings/settings-nav'

export const metadata: Metadata = { title: 'Settings' }

/* One page with a second-level list on its left; each section is a column of cards. */
export default function SettingsLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <PageHeader title="Settings" />
      <div className="flex flex-col gap-6 px-4 py-6 sm:px-6 md:flex-row md:gap-12 md:py-8">
        <SettingsNav />
        <div className="min-w-0 max-w-[760px] flex-1">{children}</div>
      </div>
    </>
  )
}
