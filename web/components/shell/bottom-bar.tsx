'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { DotsThree, Plus } from '@phosphor-icons/react'
import { cn } from '@/lib/utils'
import { Dot } from './legend'
import { isActive, NEW_SEARCH_HREF, PRIMARY_NAV, type NavItem } from './nav'
import { PINE_SCOPE } from './pine'

const byHref = (href: string) => PRIMARY_NAV.find((item) => item.href === href)!

const SLOT = 'relative flex min-h-14 flex-1 flex-col items-center justify-center gap-0.5 type-hint transition-colors duration-[var(--dur-move)]'

function BarLink({ item }: { item: NavItem }) {
  const active = isActive(item, usePathname())
  return (
    <Link href={item.href} aria-current={active ? 'page' : undefined} className={cn(SLOT, active ? 'font-semibold text-cream' : 'text-cream/70 hover:text-cream')}>
      {active ? <Dot className="absolute top-1.5" /> : null}
      <item.icon aria-hidden="true" className="size-5" weight={active ? 'fill' : 'regular'} />
      {item.label}
    </Link>
  )
}

/** Phones: Home, Searches, New (the solid one), Lists, and More for everything else. Pine, as the sidebar is. */
export function BottomBar({ onMore }: { onMore: () => void }) {
  return (
    <nav
      aria-label="Main"
      className={cn(PINE_SCOPE, 'fixed inset-x-0 bottom-0 z-40 flex items-stretch border-t border-line pb-[env(safe-area-inset-bottom)] sm:hidden')}
    >
      <BarLink item={byHref('/app')} />
      <BarLink item={byHref('/app/searches')} />
      <div className="flex flex-1 items-center justify-center">
        <Link
          href={NEW_SEARCH_HREF}
          aria-label="New search"
          className="grid size-11 place-items-center rounded-full bg-cream text-pine transition-colors duration-[var(--dur-move)] hover:bg-cream/90"
        >
          <Plus aria-hidden="true" className="size-5" weight="bold" />
        </Link>
      </div>
      <BarLink item={byHref('/app/lists')} />
      <button type="button" onClick={onMore} aria-haspopup="dialog" className={cn(SLOT, 'cursor-pointer text-cream/70 hover:text-cream')}>
        <DotsThree aria-hidden="true" className="size-5" weight="bold" />
        More
      </button>
    </nav>
  )
}
