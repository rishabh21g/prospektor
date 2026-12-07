'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { visibleSettings, type SettingsItem } from '@/components/shell/nav'
import { EXTRA_SETTINGS } from '@/components/shell/settings-nav'
import { Sidebar, SidebarItem, SidebarNav, SidebarSection } from '@/components/wensity/sidebar'
import { useSession } from '@/lib/client/queries/session'
import { cn } from '@/lib/utils'

/* The Wensity sidebar, flat on the sheet: a column beside the page on wide screens, a row that
   scrolls sideways above it on a phone. */
const ROOT = cn(
  'h-auto shrink-0 overflow-visible border-r-0 bg-transparent',
  'md:sticky md:top-6 md:self-start',
  'max-md:-mx-4 max-md:w-[calc(100%+2rem)]! max-md:border-b max-md:border-line',
)
const SECTION = 'py-0 max-md:[&>div]:flex-row max-md:[&>div]:gap-1 max-md:[&>div]:px-4 md:[&>div]:px-0'

/** The second-level list beside every settings page, in mono labels. Pages the role cannot use are left out. */
export function SettingsNav() {
  const pathname = usePathname()
  const session = useSession()
  const extra = EXTRA_SETTINGS.map((entry) => entry(session)).filter((item): item is SettingsItem => item !== null)
  const items = [...visibleSettings(session.role), ...extra]
  return (
    <Sidebar aria-label="Settings" width={208} className={ROOT}>
      <SidebarNav className="no-scrollbar overflow-y-visible py-0 max-md:overflow-x-auto">
        <SidebarSection className={SECTION}>
          {items.map((item) => {
            const href = `/app/settings/${item.slug}`
            const active = pathname === href || pathname.startsWith(`${href}/`)
            return (
              <SidebarItem
                key={item.slug}
                asChild
                active={active}
                className={cn(
                  'h-9 w-auto shrink-0 gap-2.5 rounded-control px-3 font-mono text-[0.75rem] font-normal uppercase tracking-[0.08em] max-md:h-11 md:w-full',
                  active ? 'text-ink md:bg-paper-raised md:shadow-[inset_0_0_0_1px_var(--line)]' : 'text-ink-2 hover:bg-transparent hover:text-ink',
                )}
              >
                <Link href={href}>
                  <span aria-hidden="true" className={cn('size-1.5 shrink-0 rounded-full transition-colors duration-200 max-md:hidden', active ? 'bg-flag' : 'bg-line-strong')} />
                  {item.label}
                  {active ? <span aria-hidden="true" className="absolute inset-x-3 bottom-0 h-0.5 bg-flag md:hidden" /> : null}
                </Link>
              </SidebarItem>
            )
          })}
        </SidebarSection>
      </SidebarNav>
    </Sidebar>
  )
}
