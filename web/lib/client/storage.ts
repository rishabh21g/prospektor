'use client'

import { useCallback, useSyncExternalStore } from 'react'

const CHANGED = 'pk:storage'

function subscribe(onChange: () => void) {
  window.addEventListener('storage', onChange)
  window.addEventListener(CHANGED, onChange)
  return () => {
    window.removeEventListener('storage', onChange)
    window.removeEventListener(CHANGED, onChange)
  }
}

function read(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

/** A preference kept in localStorage (never data or credentials). Null on the server and when unset. */
export function useStoredPreference(key: string): [string | null, (value: string) => void] {
  const value = useSyncExternalStore(subscribe, () => read(key), () => null)
  const set = useCallback(
    (next: string) => {
      try {
        window.localStorage.setItem(key, next)
      } catch {
        // Storage can be unavailable (private mode); the preference is then not kept.
      }
      window.dispatchEvent(new Event(CHANGED))
    },
    [key],
  )
  return [value, set]
}

/** Whether a media query matches. `onServer` is what the first paint assumes. */
export function useMediaQuery(query: string, onServer: boolean): boolean {
  const subscribeQuery = useCallback(
    (onChange: () => void) => {
      const list = window.matchMedia(query)
      list.addEventListener('change', onChange)
      return () => list.removeEventListener('change', onChange)
    },
    [query],
  )
  return useSyncExternalStore(subscribeQuery, () => window.matchMedia(query).matches, () => onServer)
}

const never = () => () => {}

/** False on the server and during hydration, true afterwards. */
export function useHydrated(): boolean {
  return useSyncExternalStore(never, () => true, () => false)
}
