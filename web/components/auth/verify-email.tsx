'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { buttonVariants } from '@/components/wensity/button'
import { Skeleton } from '@/components/wensity/skeleton'
import { authProblem } from '@/lib/auth-errors'
import { verifyEmail } from '@/lib/client/auth'
import { DEFAULT_NEXT } from '@/lib/safe-next'
import { AuthHeading } from './auth-frame'
import { FormMessage } from './fields'

type Outcome = { state: 'confirmed' } | { state: 'failed'; message: string; expired: boolean }

// A link's token is single-use, and an effect can run twice in development: one request per token.
const attempts = new Map<string, Promise<Outcome>>()

function confirm(token: string): Promise<Outcome> {
  let attempt = attempts.get(token)
  if (!attempt) {
    attempt = verifyEmail(token).then(
      () => ({ state: 'confirmed' }) as const,
      (error) => {
        const problem = authProblem(error, 'verify')
        return { state: 'failed', message: problem.form ?? 'This link could not be confirmed.', expired: problem.offer === 'new-link' } as const
      },
    )
    attempts.set(token, attempt)
  }
  return attempt
}

/** Confirms the address as the page opens, then says what that unlocked. */
export function VerifyEmail({ token, creditsWaiting }: { token: string | null; creditsWaiting: number | null }) {
  const [outcome, setOutcome] = useState<Outcome | null>(null)

  useEffect(() => {
    if (!token) return
    let live = true
    confirm(token).then((result) => {
      if (live) setOutcome(result)
    })
    return () => {
      live = false
    }
  }, [token])

  if (!token || outcome?.state === 'failed') {
    const expired = !token || (outcome?.state === 'failed' && outcome.expired)
    return (
      <div className="space-y-8">
        <AuthHeading>{expired ? 'This link has expired.' : 'Your email could not be confirmed.'}</AuthHeading>
        {outcome?.state === 'failed' && !expired ? <FormMessage>{outcome.message}</FormMessage> : null}
        <p className="text-ink-2">Sign in and send yourself a new confirmation link from the banner at the top of the app.</p>
        <Link href={DEFAULT_NEXT} className={buttonVariants({ className: 'max-sm:w-full' })}>
          Continue
        </Link>
      </div>
    )
  }

  if (!outcome) {
    return (
      <div className="space-y-4" aria-busy="true" aria-label="Confirming your email">
        <Skeleton className="h-9 w-64" />
        <Skeleton className="h-9 w-28" />
      </div>
    )
  }

  return (
    <div className="space-y-8">
      <AuthHeading lead={creditsWaiting ? `Your ${creditsWaiting.toLocaleString('en')} credits are ready.` : undefined}>
        Your email is confirmed.
      </AuthHeading>
      <Link href={DEFAULT_NEXT} className={buttonVariants({ className: 'max-sm:w-full' })}>
        Continue
      </Link>
    </div>
  )
}
