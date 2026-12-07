'use client'

import { useCallback, useEffect, useEffectEvent, useState } from 'react'
import { ApiError, isAbort } from './api'

interface Settled<T> {
  key: string
  data?: T
  error?: ApiError
}

export interface Resource<T> {
  /** The answer for the current key, once it has arrived. */
  data: T | undefined
  /** The last answer for any key: lets a table keep its rows while the next page loads. */
  previous: T | undefined
  /** The key `previous` was loaded for. */
  previousKey: string | undefined
  error: ApiError | undefined
  loading: boolean
  reload: () => void
}

function asApiError(error: unknown): ApiError {
  return error instanceof ApiError ? error : new ApiError(0, error instanceof Error ? error.message : 'Something went wrong.')
}

/** Loads `load()` whenever `key` changes; a null key loads nothing. */
export function useResource<T>(key: string | null, load: (signal: AbortSignal) => Promise<T>): Resource<T> {
  const [settled, setSettled] = useState<Settled<T> | null>(null)
  const [last, setLast] = useState<{ key: string; data: T } | undefined>(undefined)
  const [attempt, setAttempt] = useState(0)
  const run = useEffectEvent(load)

  useEffect(() => {
    if (key === null) return
    const controller = new AbortController()
    run(controller.signal).then(
      (data) => {
        if (controller.signal.aborted) return
        setSettled({ key, data })
        setLast({ key, data })
      },
      (error: unknown) => {
        if (controller.signal.aborted || isAbort(error)) return
        setSettled({ key, error: asApiError(error) })
      },
    )
    return () => controller.abort()
  }, [key, attempt])

  const reload = useCallback(() => setAttempt((value) => value + 1), [])
  const current = settled && settled.key === key ? settled : null

  return {
    data: current?.data,
    previous: last?.data,
    previousKey: last?.key,
    error: current?.error,
    loading: key !== null && current === null,
    reload,
  }
}
