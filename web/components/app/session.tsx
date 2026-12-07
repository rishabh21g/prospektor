'use client'

import { createContext, useCallback, useContext, useMemo, useSyncExternalStore } from 'react'
import { createApi, type Api, type ApiError, type Me, type Session } from '@/lib/app/api'
import { useResource } from '@/lib/app/use-resource'

const STORAGE_KEY = 'prospektor.session'
const CHANGED = 'prospektor:session'

function subscribe(onChange: () => void) {
  window.addEventListener('storage', onChange)
  window.addEventListener(CHANGED, onChange)
  return () => {
    window.removeEventListener('storage', onChange)
    window.removeEventListener(CHANGED, onChange)
  }
}

function readRaw(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY)
  } catch {
    return null
  }
}

function parse(raw: string | null | undefined): Session | null {
  if (!raw) return null
  try {
    const value = JSON.parse(raw) as Partial<Session>
    return typeof value.baseUrl === 'string' && typeof value.key === 'string' ? { baseUrl: value.baseUrl, key: value.key } : null
  } catch {
    return null
  }
}

interface SessionValue {
  /** False until the browser's storage has been read (the server cannot know). */
  ready: boolean
  session: Session | null
  api: Api | null
  me: Me | undefined
  meError: ApiError | undefined
  meLoading: boolean
  /** Re-reads the balance; call after anything that moves credits. */
  refreshMe: () => void
  connect: (session: Session) => void
  disconnect: () => void
}

const SessionContext = createContext<SessionValue | null>(null)

export function SessionProvider({ children }: { children: React.ReactNode }) {
  const raw = useSyncExternalStore<string | null | undefined>(subscribe, readRaw, () => undefined)
  const session = useMemo(() => parse(raw), [raw])
  const api = useMemo(() => (session ? createApi(session) : null), [session])
  const me = useResource<Me>(api ? (raw ?? null) : null, (signal) => api!.me(signal))

  const connect = useCallback((next: Session) => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next))
    } catch {
      // Storage refused (private mode): the session cannot be kept.
    }
    window.dispatchEvent(new Event(CHANGED))
  }, [])

  const disconnect = useCallback(() => {
    try {
      window.localStorage.removeItem(STORAGE_KEY)
    } catch {
      // Nothing was stored.
    }
    window.dispatchEvent(new Event(CHANGED))
  }, [])

  const value = useMemo<SessionValue>(
    () => ({
      ready: raw !== undefined,
      session,
      api,
      // Keep the last known account while the balance is being re-read.
      me: me.data ?? (!me.error && me.previousKey === raw ? me.previous : undefined),
      meError: me.error,
      meLoading: me.loading,
      refreshMe: me.reload,
      connect,
      disconnect,
    }),
    [raw, session, api, me.data, me.previous, me.previousKey, me.error, me.loading, me.reload, connect, disconnect],
  )

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}

export function useSession(): SessionValue {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession must be used inside SessionProvider')
  return value
}

interface Connected {
  api: Api
  me: Me
  refreshMe: () => void
}

const ConnectedContext = createContext<Connected | null>(null)

export function ConnectedProvider({ value, children }: { value: Connected; children: React.ReactNode }) {
  return <ConnectedContext.Provider value={value}>{children}</ConnectedContext.Provider>
}

/** For the screens behind the connect step: the API client and the account are always there. */
export function useApp(): Connected {
  const value = useContext(ConnectedContext)
  if (!value) throw new Error('useApp must be used inside the connected app shell')
  return value
}
