import type { Metadata } from 'next'
import { VerifyEmail } from '@/components/auth/verify-email'
import { first, metaOrNull } from '@/lib/server/auth'

export const metadata: Metadata = { title: 'Confirm your email', referrer: 'no-referrer' }

export default async function VerifyEmailPage({ searchParams }: { searchParams: Promise<{ token?: string | string[] }> }) {
  const token = first((await searchParams).token) ?? null
  const meta = await metaOrNull()
  // The starting credits wait for this step only where verification is required.
  const creditsWaiting = meta?.email_verification_required ? meta.signup_credits : null
  return <VerifyEmail token={token} creditsWaiting={creditsWaiting} />
}
