'use client'

import { useState } from 'react'
import { Alert } from '@/components/wensity/alert'
import { Button } from '@/components/wensity/button'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { waitText } from '@/lib/auth-errors'
import { resendVerification } from '@/lib/client/auth'
import { useMeta, useSession } from '@/lib/client/queries/session'

const count = new Intl.NumberFormat('en')

/** Shown only where verification is required; in the first build it never is (auth.md §8). */
function VerifyEmailBanner() {
  const { user } = useSession()
  const { signup_credits: credits } = useMeta()
  const [state, setState] = useState<{ sending: boolean; note: string | null }>({ sending: false, note: null })

  async function resend() {
    setState({ sending: true, note: null })
    try {
      await resendVerification()
      setState({ sending: false, note: `Sent to ${user.email}.` })
    } catch (error) {
      const note =
        error instanceof ApiError
          ? error.status === 429
            ? `Too many requests. Try again in ${waitText(error.retryAfter ?? 60)}.`
            : error.message
          : UNREACHABLE_MESSAGE
      setState({ sending: false, note })
    }
  }

  return (
    <Alert
      variant="warning"
      density="compact"
      className="motion-safe:animate-none"
      title={`Confirm your email to get your ${count.format(credits)} starting credits.`}
      description={state.note ?? `We sent a link to ${user.email}.`}
      action={
        <Button variant="outline" size="sm" loading={state.sending} onClick={resend}>
          Send again
        </Button>
      }
    />
  )
}

/**
 * The one slot under the page header for organisation-wide notices: one at a time,
 * most severe first. Present on load; it never slides in.
 */
export function Banner() {
  const { user } = useSession()
  const meta = useMeta()
  if (meta.email_verification_required && !user.email_verified) return <VerifyEmailBanner />
  return null
}
