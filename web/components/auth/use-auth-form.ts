'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError } from '@/lib/api-error'
import { authProblem, lockText, type AuthForm, type AuthProblem } from '@/lib/auth-errors'

interface Lock {
  until: number
  code: string
}

/** Seconds left on a lock, ticking once a second; 0 when there is none. */
function useLockSeconds(lock: Lock | null, onExpire: () => void): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!lock) return
    const timer = window.setInterval(() => {
      const current = Date.now()
      setNow(current)
      if (current >= lock.until) onExpire()
    }, 1000)
    return () => window.clearInterval(timer)
  }, [lock, onExpire])
  return lock ? Math.max(0, Math.ceil((lock.until - now) / 1000)) : 0
}

/**
 * Submission state shared by the auth forms: one request at a time, the API error
 * mapped to what the screen says, and the form held disabled for Retry-After.
 */
export function useAuthForm(form: AuthForm) {
  const [pending, setPending] = useState(false)
  const [problem, setProblem] = useState<AuthProblem | null>(null)
  const [lock, setLock] = useState<Lock | null>(null)
  const busy = useRef(false)

  const unlock = useCallback(() => {
    setLock(null)
    setProblem(null)
  }, [])
  const lockSeconds = useLockSeconds(lock, unlock)

  const run = useCallback(
    async (action: () => Promise<void>): Promise<AuthProblem | null> => {
      if (busy.current) return null
      busy.current = true
      setPending(true)
      setProblem(null)
      try {
        await action()
      } catch (error) {
        const next = authProblem(error, form)
        setProblem(next)
        if (next.lockSeconds) {
          setLock({ until: Date.now() + next.lockSeconds * 1000, code: error instanceof ApiError ? error.code : '' })
        }
        setPending(false)
        busy.current = false
        return next
      }
      // On success the caller navigates away or calls done(); until then the button stays working.
      return null
    },
    [form],
  )

  const done = useCallback(() => {
    busy.current = false
    setPending(false)
  }, [])

  const message = lock && lockSeconds > 0 ? lockText(form, lock.code, lockSeconds) : (problem?.form ?? null)

  return { pending, problem, message, locked: Boolean(lock) && lockSeconds > 0, run, done }
}
