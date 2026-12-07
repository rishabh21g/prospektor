'use client'

import { useState } from 'react'
import { useTheme } from 'next-themes'
import { CaretUpDown, SignOut } from '@phosphor-icons/react'
import { Avatar, AvatarFallback } from '@/components/wensity/avatar'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/wensity/dropdown-menu'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { signOut, switchOrg } from '@/lib/client/auth'
import { useSession } from '@/lib/client/queries/session'
import { useHydrated } from '@/lib/client/storage'
import { cn } from '@/lib/utils'
import { loadPage } from '@/lib/client/navigate'

function initials(name: string, email: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean)
  if (words.length >= 2) return `${words[0][0]}${words[words.length - 1][0]}`.toUpperCase()
  return (words[0] ?? email).slice(0, 2).toUpperCase()
}

const reason = (error: unknown) => (error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE)

/** Name, organisation switcher (when there is more than one), theme and sign out. */
export function AccountMenu({ collapsed = false }: { collapsed?: boolean }) {
  const { user, org, memberships } = useSession()
  const { theme, setTheme } = useTheme()
  const hydrated = useHydrated()
  const toasts = useToastManager()
  const [busy, setBusy] = useState(false)
  const displayName = user.name || user.email

  async function leave() {
    setBusy(true)
    try {
      await signOut()
    } catch (error) {
      setBusy(false)
      toasts.add({ type: 'error', title: 'You are still signed in.', description: reason(error) })
      return
    }
    loadPage('/login')
  }

  async function changeOrg(orgId: string) {
    if (orgId === org?.id) return
    setBusy(true)
    try {
      await switchOrg(orgId)
    } catch (error) {
      setBusy(false)
      toasts.add({ type: 'error', title: 'The organisation was not changed.', description: reason(error) })
      return
    }
    // Everything on screen belongs to the old organisation: start again from Home.
    loadPage('/app')
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          disabled={busy}
          aria-busy={busy || undefined}
          aria-label={`Account menu: ${displayName}${org ? `, ${org.name}` : ''}`}
          className={cn(
            'flex cursor-pointer items-center gap-2.5 rounded-control text-left transition-colors duration-[var(--dur-move)] hover:bg-paper-raised disabled:opacity-50',
            collapsed ? 'size-10 justify-center' : 'w-full px-2.5 py-2',
          )}
        >
          <Avatar size="xs" className="shrink-0">
            <AvatarFallback tone="neutral">{initials(user.name, user.email)}</AvatarFallback>
          </Avatar>
          {collapsed ? null : (
            <>
              <span className="min-w-0 flex-1">
                <span className="type-strong block truncate text-ink">{displayName}</span>
                {org ? <span className="type-hint block truncate text-ink-2">{org.name}</span> : null}
              </span>
              <CaretUpDown aria-hidden="true" className="size-4 shrink-0 text-ink-3" />
            </>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="top" align="start" className="w-60">
        <DropdownMenuLabel className="truncate">{user.email}</DropdownMenuLabel>
        {memberships.length > 1 ? (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuLabel>Organisation</DropdownMenuLabel>
            <DropdownMenuRadioGroup value={org?.id ?? ''} onValueChange={(value) => changeOrg(String(value))}>
              {memberships.map((membership) => (
                <DropdownMenuRadioItem key={membership.org_id} value={membership.org_id}>
                  <span className="truncate">{membership.org_name}</span>
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
          </>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Theme</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={hydrated ? (theme ?? 'light') : 'light'} onValueChange={(value) => setTheme(String(value))}>
          <DropdownMenuRadioItem value="light" closeOnClick={false}>
            Light
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="dark" closeOnClick={false}>
            Dark
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="system" closeOnClick={false}>
            Match my device
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onClick={leave}>
          <SignOut aria-hidden="true" className="size-4" />
          Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
