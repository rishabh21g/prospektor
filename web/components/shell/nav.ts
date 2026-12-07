/* The shell's destinations, in the order a search is lived: start, find, review, send. */

// The server-safe entry: this module is also read by server components (states, settings).
import { Gear, House, ListChecks, ListMagnifyingGlass, PlugsConnected, ShieldCheck, Storefront } from '@phosphor-icons/react/dist/ssr'
import type { Icon } from '@phosphor-icons/react'
import type { Role } from '@/lib/types/api'

export interface NavItem {
  href: string
  label: string
  icon: Icon
  /** The key after G that jumps here. */
  goKey?: string
}

export const NEW_SEARCH_HREF = '/app/searches/new'
export const USAGE_HREF = '/app/settings/usage'

export const PRIMARY_NAV: NavItem[] = [
  { href: '/app', label: 'Home', icon: House, goKey: 'h' },
  { href: '/app/searches', label: 'Searches', icon: ListMagnifyingGlass, goKey: 's' },
  { href: '/app/leads', label: 'Leads', icon: Storefront, goKey: 'l' },
  { href: '/app/lists', label: 'Lists', icon: ListChecks },
  { href: '/app/integrations', label: 'Integrations', icon: PlugsConnected, goKey: 'i' },
]

export const SETTINGS_ITEM: NavItem = { href: '/app/settings', label: 'Settings', icon: Gear }

/** Shown only to a platform admin (`SessionInfo.is_platform_admin`, docs/adr/0010). */
export const ADMIN_ITEM: NavItem = { href: '/app/admin', label: 'Admin', icon: ShieldCheck }

/** Whether `pathname` belongs to `item`. New search is its own action, not part of Searches. */
export function isActive(item: NavItem, pathname: string): boolean {
  if (item.href === '/app') return pathname === '/app'
  if (pathname === NEW_SEARCH_HREF) return false
  return pathname === item.href || pathname.startsWith(`${item.href}/`)
}

export interface SettingsItem {
  slug: string
  label: string
  /** The lowest role that sees the page at all; others have it removed from navigation. */
  minRole?: Role
}

export const SETTINGS_NAV: SettingsItem[] = [
  { slug: 'sources', label: 'Data sources' },
  { slug: 'suppression', label: 'Suppression list' },
  { slug: 'usage', label: 'Usage and credits' },
  { slug: 'api-keys', label: 'API keys', minRole: 'admin' },
  { slug: 'team', label: 'Team' },
  { slug: 'organisation', label: 'Organisation', minRole: 'admin' },
  { slug: 'account', label: 'Your account' },
]

const RANK: Record<Role, number> = { member: 0, admin: 1, owner: 2 }

export const roleAtLeast = (role: Role | null, min: Role) => role !== null && RANK[role] >= RANK[min]

export const visibleSettings = (role: Role | null) => SETTINGS_NAV.filter((item) => !item.minRole || roleAtLeast(role, item.minRole))
