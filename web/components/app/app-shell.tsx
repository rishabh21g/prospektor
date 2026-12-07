'use client'

import { useMemo, useState } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import { IconChevronDown, IconCoins, IconLogout } from '@tabler/icons-react'
import { ThemeToggle } from '@/components/theme-toggle'
import { Button } from '@/components/wensity/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/wensity/popover'
import { Skeleton } from '@/components/wensity/skeleton'
import { Mark, Wordmark } from '@/components/wordmark'
import type { Me } from '@/lib/app/api'
import { count } from '@/lib/app/format'
import { cn } from '@/lib/utils'
import { ErrorPanel } from './bits'
import { Connect } from './connect'
import { ConnectedProvider, SessionProvider, useSession } from './session'

const LINKS = [
  { href: '/app', label: 'New search', match: (path: string) => path === '/app' },
  { href: '/app/searches', label: 'Searches', match: (path: string) => path.startsWith('/app/searches') },
  { href: '/app/usage', label: 'Usage', match: (path: string) => path.startsWith('/app/usage') },
]

const FRAME = 'mx-auto w-full max-w-[88rem] px-4 sm:px-6'

function AppNav({ className }: { className?: string }) {
  const pathname = usePathname()
  return (
    <nav aria-label="App" className={className}>
      <ul className="flex items-stretch gap-1">
        {LINKS.map((link) => {
          const active = link.match(pathname)
          return (
            <li key={link.href} className="flex">
              <Link
                href={link.href}
                aria-current={active ? 'page' : undefined}
                className={cn(
                  'relative flex items-center rounded-md px-2.5 text-sm transition-colors',
                  active ? 'font-medium text-text-0' : 'text-text-1 hover:text-text-0',
                )}
              >
                {link.label}
                {active ? <span aria-hidden="true" className="absolute inset-x-2.5 -bottom-px h-0.5 rounded-full bg-primary" /> : null}
              </Link>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}

function Account({ me, baseUrl, onDisconnect }: { me: Me; baseUrl: string; onDisconnect: () => void }) {
  const [open, setOpen] = useState(false)
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label={`Account: ${me.org_name}, ${count(me.balance)} credits`}
          className="inline-flex h-9 min-w-0 cursor-pointer items-center gap-2 rounded-lg border border-line pl-3 pr-2 text-sm text-text-0 transition-colors hover:bg-surface-2"
        >
          <span className="hidden min-w-0 max-w-[14rem] truncate sm:block">{me.org_name}</span>
          <span aria-hidden="true" className="hidden h-4 w-px bg-line sm:block" />
          <IconCoins aria-hidden="true" className="size-4 shrink-0 text-text-2" stroke={1.7} />
          <span className="readout text-[13px] font-medium" data-testid="balance">
            {count(me.balance)}
          </span>
          <IconChevronDown aria-hidden="true" className="size-3.5 shrink-0 text-text-2" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(20rem,calc(100vw-2rem))] p-0">
        <div className="space-y-3 p-4">
          <div>
            <p className="text-sm font-semibold text-text-0">{me.org_name}</p>
            <p className="readout mt-0.5 text-[12px] text-text-1">{me.org_id}</p>
          </div>
          <dl className="space-y-1.5 text-[13px]">
            <div className="flex justify-between gap-4">
              <dt className="text-text-1">Credits available</dt>
              <dd className="readout font-medium text-text-0">{count(me.balance)}</dd>
            </div>
            <div className="flex justify-between gap-4">
              <dt className="shrink-0 text-text-1">API</dt>
              <dd className="readout min-w-0 truncate text-text-0">{baseUrl}</dd>
            </div>
          </dl>
          <p className="text-[12px] leading-relaxed text-text-1">
            Your API key is stored in this browser. Disconnecting removes it from here; it keeps working elsewhere until it is revoked.
          </p>
        </div>
        <div className="flex items-center justify-between gap-2 border-t border-line p-2.5">
          <Link
            href="/app/usage"
            onClick={() => setOpen(false)}
            className="rounded-md px-2 py-1.5 text-[13px] text-text-1 underline-offset-4 hover:text-text-0 hover:underline"
          >
            See usage
          </Link>
          <Button variant="outline" size="sm" leftIcon={<IconLogout />} onClick={onDisconnect}>
            Disconnect
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}

function Frame({ account, children }: { account?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="sticky top-0 z-50 border-b border-line bg-surface-0/85 backdrop-blur-md">
        <div className={cn(FRAME, 'flex h-14 items-stretch justify-between gap-3')}>
          <div className="flex min-w-0 items-stretch gap-6">
            <Link href="/app" aria-label="Prospektor, new search" className="flex items-center rounded-md">
              <Wordmark className="max-sm:hidden" />
              <Mark className="size-7 sm:hidden" />
            </Link>
            <AppNav className="hidden md:flex" />
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {account}
            <ThemeToggle />
          </div>
        </div>
        <div className={cn(FRAME, 'border-t border-line-soft md:hidden')}>
          <AppNav className="-mx-2.5 flex h-10" />
        </div>
      </header>
      <main id="main" className={cn(FRAME, 'flex-1 pb-20 pt-6 sm:pt-8')}>
        {children}
      </main>
    </div>
  )
}

function Gate({ children }: { children: React.ReactNode }) {
  const { ready, session, api, me, meError, refreshMe, disconnect } = useSession()
  const connected = useMemo(() => (api && me ? { api, me, refreshMe } : null), [api, me, refreshMe])

  // Before hydration the stored key is unknown: hold an empty frame rather than flash the connect form.
  if (!ready) return <Frame>{null}</Frame>

  if (!session || !api) return <Connect />

  if (meError && !me) {
    if (meError.status === 401) {
      return (
        <Connect
          initialBaseUrl={session.baseUrl}
          notice="The key stored in this browser was rejected. It may have been revoked. Paste a current key to continue."
        />
      )
    }
    return (
      <Frame>
        <div className="mx-auto max-w-xl space-y-4 pt-8">
          <ErrorPanel error={meError} onRetry={refreshMe} />
          <p className="text-[13px] text-text-1">
            Connected to <span className="readout text-text-0">{api.baseUrl}</span>.{' '}
            <button type="button" onClick={disconnect} className="cursor-pointer underline underline-offset-4 hover:text-text-0">
              Disconnect and use another address
            </button>
          </p>
        </div>
      </Frame>
    )
  }

  if (!connected) {
    return (
      <Frame account={<Skeleton className="h-9 w-32 rounded-lg" />}>
        <div className="space-y-4 pt-2" aria-busy="true" aria-label="Loading your account">
          <Skeleton className="h-8 w-56" />
          <Skeleton className="h-64 w-full rounded-lg" />
        </div>
      </Frame>
    )
  }

  return (
    <ConnectedProvider value={connected}>
      <Frame account={<Account me={connected.me} baseUrl={api.baseUrl} onDisconnect={disconnect} />}>{children}</Frame>
    </ConnectedProvider>
  )
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <SessionProvider>
      <Gate>{children}</Gate>
    </SessionProvider>
  )
}
