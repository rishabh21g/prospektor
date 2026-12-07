'use client'

import { createContext, useCallback, useContext, useMemo, useState } from 'react'
import { Sheet, SheetContent } from '@/components/wensity/sheet'
import { useHydrated, useMediaQuery, useStoredPreference } from '@/lib/client/storage'
import { BottomBar } from './bottom-bar'
import { ShellSidebar } from './shell-sidebar'
import { useShellShortcuts } from './use-shortcuts'

const SIDEBAR_KEY = 'pk.sidebar'

interface ShellContextValue {
  /** Opens the navigation drawer (tablet menu button, phone "More"). */
  openDrawer: () => void
}

const ShellContext = createContext<ShellContextValue | null>(null)

export function useShell(): ShellContextValue {
  const shell = useContext(ShellContext)
  if (!shell) throw new Error('useShell needs the app shell above it.')
  return shell
}

/**
 * The frame around every signed-in page: a pine sidebar from 1024px (a rail by default under
 * 1280px), the same sidebar in a drawer from 640px, a pine bottom bar on phones. No top bar.
 */
export function AppShell({ children }: { children: React.ReactNode }) {
  const [stored, setStored] = useStoredPreference(SIDEBAR_KEY)
  const wide = useMediaQuery('(min-width: 1280px)', true)
  const hydrated = useHydrated()
  const [drawerOpen, setDrawerOpen] = useState(false)

  // A stored choice wins; otherwise the rail is the default below 1280px.
  const collapsed = stored ? stored === 'collapsed' : !wide
  const setCollapsed = useCallback((next: boolean) => setStored(next ? 'collapsed' : 'open'), [setStored])
  const toggleSidebar = useCallback(() => setCollapsed(!collapsed), [collapsed, setCollapsed])
  useShellShortcuts(toggleSidebar)

  const openDrawer = useCallback(() => setDrawerOpen(true), [])
  const closeDrawer = useCallback(() => setDrawerOpen(false), [])
  const shell = useMemo(() => ({ openDrawer }), [openDrawer])

  return (
    <ShellContext.Provider value={shell}>
      <div className="flex h-dvh">
        <div className="hidden lg:block">
          <ShellSidebar collapsed={collapsed} onCollapsedChange={setCollapsed} animate={hydrated} />
        </div>
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 overflow-y-auto outline-none max-sm:pb-[calc(3.5rem+env(safe-area-inset-bottom))]">
          {children}
        </main>
      </div>
      <BottomBar onMore={openDrawer} />
      <Sheet open={drawerOpen} onOpenChange={setDrawerOpen}>
        <SheetContent side="left" showClose={false} accessibilityTitle="Navigation" className="w-[232px] max-w-[85vw] border-r-0 bg-pine p-0 lg:hidden">
          <ShellSidebar onNavigate={closeDrawer} className="border-r-0" />
        </SheetContent>
      </Sheet>
    </ShellContext.Provider>
  )
}
