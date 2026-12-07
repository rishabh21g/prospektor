'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { useSession } from '@/lib/client/queries/session'
import { cn } from '@/lib/utils'
import type { SessionInfo } from '@/lib/types/api'
import { visibleSettings, type SettingsItem } from './nav'

/**
 * Entries that do not depend on the organisation role (a platform section, say). Each is asked
 * with the session and answers with its item, or null to stay hidden; they follow the role's pages.
 */
export const EXTRA_SETTINGS: ((session: SessionInfo) => SettingsItem | null)[] = []

/** The second-level list beside every settings page. Pages the role cannot use are left out. */
export function SettingsNav() {
  const pathname = usePathname()
  const session = useSession()
  const extra = EXTRA_SETTINGS.map((entry) => entry(session)).filter((item): item is SettingsItem => item !== null)
  const items = [...visibleSettings(session.role), ...extra]
  return (
    <nav aria-label="Settings" className="max-md:-mx-4 max-md:overflow-x-auto max-md:border-b max-md:border-line max-md:px-4 no-scrollbar md:w-48 md:shrink-0">
      <ul className="flex gap-1 md:flex-col md:gap-px">
        {items.map((item) => {
          const href = `/app/settings/${item.slug}`
          const active = pathname === href || pathname.startsWith(`${href}/`)
          return (
            <li key={item.slug} className="shrink-0">
              <Link
                href={href}
                aria-current={active ? 'page' : undefined}
                className={cn(
                  'relative flex h-9 items-center whitespace-nowrap rounded-sm px-3 transition-colors duration-[var(--dur-instant)] max-md:h-11',
                  active ? 'font-semibold text-ink' : 'text-ink-2 hover:bg-paper-sunk hover:text-ink',
                )}
              >
                {active ? <span aria-hidden="true" className="absolute bg-ink max-md:inset-x-3 max-md:bottom-0 max-md:h-0.5 md:inset-y-1.5 md:left-0 md:w-0.5" /> : null}
                {item.label}
              </Link>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}
