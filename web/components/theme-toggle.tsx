'use client'

import { useSyncExternalStore } from 'react'
import { useTheme } from 'next-themes'
import { AnimatedThemeToggler } from '@/components/ui/animated-theme-toggler'

const subscribeNever = () => () => {}

/** The stored theme is only known in the browser, so the server renders the default. */
function useIsClient() {
  return useSyncExternalStore(subscribeNever, () => true, () => false)
}

export function ThemeToggle() {
  const { resolvedTheme, setTheme } = useTheme()
  const isClient = useIsClient()
  const theme = isClient && resolvedTheme === 'light' ? 'light' : 'dark'

  return (
    <AnimatedThemeToggler
      theme={theme}
      onThemeChange={setTheme}
      aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
      className="inline-flex size-9 shrink-0 cursor-pointer items-center justify-center rounded-lg border border-line text-text-1 transition-colors hover:bg-surface-2 hover:text-text-0 [&_svg]:size-4"
    />
  )
}
