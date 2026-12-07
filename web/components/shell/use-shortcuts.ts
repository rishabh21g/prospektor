'use client'

import { useEffect, useRef } from 'react'
import { useRouter } from 'next/navigation'
import { NEW_SEARCH_HREF, PRIMARY_NAV } from './nav'

const GO_WINDOW_MS = 1200

function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  return target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)
}

/**
 * The shell's own keys (information-architecture §8): `[` for the sidebar, N for a new
 * search, G then H, S, L or I to go somewhere. Off while a text field has focus.
 */
export function useShellShortcuts(toggleSidebar: () => void) {
  const router = useRouter()
  const goUntil = useRef(0)

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey || event.defaultPrevented || typing(event.target)) return
      const key = event.key.toLowerCase()

      if (performance.now() < goUntil.current) {
        goUntil.current = 0
        const destination = PRIMARY_NAV.find((item) => item.goKey === key)
        if (destination) {
          event.preventDefault()
          router.push(destination.href)
        }
        return
      }
      if (key === 'g') goUntil.current = performance.now() + GO_WINDOW_MS
      else if (key === '[') toggleSidebar()
      else if (key === 'n') {
        event.preventDefault()
        router.push(NEW_SEARCH_HREF)
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [router, toggleSidebar])
}
