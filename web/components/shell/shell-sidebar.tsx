'use client'

import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { Plus } from '@phosphor-icons/react'
import { SupportChips } from '@/components/support/support-links'
import { buttonVariants } from '@/components/wensity/button'
import { Sidebar, SidebarFooter, SidebarHeader, SidebarItem, SidebarNav, SidebarSection } from '@/components/wensity/sidebar'
import { useSession } from '@/lib/client/queries/session'
import { cn } from '@/lib/utils'
import { AccountMenu } from './account-menu'
import { CreditBalance } from './credit-balance'
import { Dot } from './legend'
import { ADMIN_ITEM, isActive, NEW_SEARCH_HREF, PRIMARY_NAV, SETTINGS_ITEM, type NavItem } from './nav'
import { PINE_SCOPE } from './pine'
import { Mark, Wordmark } from './wordmark'

function NavLink({ item, collapsed, onNavigate }: { item: NavItem; collapsed: boolean; onNavigate?: () => void }) {
  const active = isActive(item, usePathname())
  return (
    <SidebarItem
      asChild
      active={active}
      className={cn(
        'h-9 gap-3 rounded-full transition-colors duration-[var(--dur-move)]',
        active ? 'bg-pine-raised text-cream' : 'text-cream/70 hover:bg-transparent hover:text-cream',
        collapsed && 'justify-center px-0',
      )}
    >
      <Link href={item.href} onClick={onNavigate} title={collapsed ? item.label : undefined} aria-label={collapsed ? item.label : undefined}>
        <item.icon aria-hidden="true" className="size-[18px] shrink-0" weight={active ? 'fill' : 'regular'} />
        {collapsed ? null : <span className="truncate">{item.label}</span>}
        {active ? <Dot className={collapsed ? 'absolute right-1.5 top-1.5' : 'ml-auto'} /> : null}
      </Link>
    </SidebarItem>
  )
}

// Wensity's section label, set as the mono stone eyebrow of the pine sidebar.
const SECTION = 'py-0 [&>div:first-child]:px-5 [&>div:first-child>*]:font-mono [&>div:first-child>*]:text-[11px] [&>div:first-child>*]:font-normal [&>div:first-child>*]:tracking-[0.12em] [&>div:first-child>*]:text-stone'

interface ShellSidebarProps {
  /** The 56px rail. Only the desktop sidebar collapses; the drawer is always open. */
  collapsed?: boolean
  onCollapsedChange?: (collapsed: boolean) => void
  /** Animate the width only after the stored preference has been applied. */
  animate?: boolean
  /** Closes the drawer after a destination is chosen. */
  onNavigate?: () => void
  className?: string
}

/** Wordmark (which collapses the desktop sidebar), New search, the destinations, Settings, then credits, support and the account. */
export function ShellSidebar({ collapsed = false, onCollapsedChange, animate = false, onNavigate, className }: ShellSidebarProps) {
  const collapsible = Boolean(onCollapsedChange)
  const isPlatformAdmin = useSession().is_platform_admin
  return (
    <Sidebar
      variant={collapsible ? 'collapsible' : 'default'}
      collapsed={collapsed}
      onCollapsedChange={onCollapsedChange}
      width={232}
      collapsedWidth={56}
      aria-label="Main"
      className={cn(
        PINE_SCOPE,
        animate ? '[transition:width_var(--dur-move)_var(--ease-move)]!' : '[transition:none]!',
        className,
      )}
    >
      <SidebarHeader className={cn(collapsed ? 'mx-2 mt-2 h-10 py-0 hover:bg-pine-raised' : 'h-16 justify-between px-4')}>
        {collapsed ? (
          /* Collapsed, the header itself is the button that expands (Wensity's sidebar). */
          <Mark />
        ) : collapsible ? (
          /* The logo is the sidebar's switch: there is no separate toggle. Home is the first destination below. */
          <button
            type="button"
            onClick={() => onCollapsedChange?.(true)}
            aria-expanded="true"
            aria-label="Collapse the sidebar"
            title="Collapse the sidebar"
            className="cursor-pointer rounded-sm"
          >
            <Wordmark className="text-xl tracking-[-0.03em]" />
          </button>
        ) : (
          <Link href="/app" onClick={onNavigate} aria-label="Prospektor, home" className="rounded-sm">
            <Wordmark className="text-xl tracking-[-0.03em]" />
          </Link>
        )}
      </SidebarHeader>

      <SidebarNav className="py-0">
        <div className="px-2 pb-5 pt-1">
          <Link
            href={NEW_SEARCH_HREF}
            onClick={onNavigate}
            aria-label={collapsed ? 'New search' : undefined}
            title={collapsed ? 'New search' : undefined}
            className={buttonVariants({ className: cn('w-full rounded-full border-cream bg-cream text-pine hover:border-cream hover:bg-cream/90', collapsed && 'mx-auto size-10 px-0') })}
          >
            <Plus aria-hidden="true" weight="bold" />
            {collapsed ? null : 'New search'}
          </Link>
        </div>
        <SidebarSection label="Workspace" className={SECTION}>
          {PRIMARY_NAV.map((item) => (
            <NavLink key={item.href} item={item} collapsed={collapsed} onNavigate={onNavigate} />
          ))}
        </SidebarSection>
        <SidebarSection label="Manage" className={cn(SECTION, 'mt-4')}>
          <NavLink item={SETTINGS_ITEM} collapsed={collapsed} onNavigate={onNavigate} />
          {isPlatformAdmin ? <NavLink item={ADMIN_ITEM} collapsed={collapsed} onNavigate={onNavigate} /> : null}
        </SidebarSection>
      </SidebarNav>

      <SidebarFooter className={cn('flex-col items-stretch gap-2 border-line px-2 py-3', collapsed && 'items-center')}>
        <CreditBalance collapsed={collapsed} onNavigate={onNavigate} />
        {collapsed ? null : <SupportChips className="flex-nowrap gap-1 px-1 [&_a]:h-6 [&_a]:bg-transparent [&_a]:px-2 [&_a]:text-[11px]" />}
        <AccountMenu collapsed={collapsed} />
      </SidebarFooter>
    </Sidebar>
  )
}
