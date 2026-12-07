'use client'

import { useEffect } from 'react'
import { setCsrfToken } from '@/lib/client/api'
import { SeedContext, type ShellSeed } from '@/lib/client/queries/session'

/** Hands the server-read session to the client cache and arms the CSRF header. */
export function SessionProvider({ seed, children }: { seed: ShellSeed; children: React.ReactNode }) {
  const token = seed.session.csrf_token
  useEffect(() => {
    setCsrfToken(token)
  }, [token])
  return <SeedContext.Provider value={seed}>{children}</SeedContext.Provider>
}
