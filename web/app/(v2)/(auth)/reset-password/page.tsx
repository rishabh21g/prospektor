import type { Metadata } from 'next'
import Link from 'next/link'
import { AuthHeading, AuthLinks } from '@/components/auth/auth-frame'
import { FormMessage, TEXT_LINK } from '@/components/auth/fields'
import { ResetPasswordForm, ResetRequestForm } from '@/components/auth/reset-forms'
import { supportEmail } from '@/lib/config'
import { first, metaOrNull } from '@/lib/server/auth'

export const metadata: Metadata = { title: 'Reset your password', referrer: 'no-referrer' }

/** Without an email provider nothing can be sent; an operator issues the link instead. */
function NoEmail() {
  const support = supportEmail()
  return (
    <FormMessage tone="neutral">
      Password reset by email is not available yet.{' '}
      {support ? (
        <>
          Write to{' '}
          <a href={`mailto:${support}`} className={TEXT_LINK}>
            {support}
          </a>{' '}
          and we will send you a link.
        </>
      ) : (
        'Contact support and we will send you a link.'
      )}
    </FormMessage>
  )
}

export default async function ResetPasswordPage({ searchParams }: { searchParams: Promise<{ token?: string | string[] }> }) {
  const token = first((await searchParams).token)

  if (token) {
    return (
      <>
        <AuthHeading>Choose a new password.</AuthHeading>
        <ResetPasswordForm token={token} />
      </>
    )
  }

  const meta = await metaOrNull()
  return (
    <>
      <AuthHeading>Reset your password.</AuthHeading>
      {meta?.email_mode === 'off' ? <NoEmail /> : <ResetRequestForm />}
      <AuthLinks>
        <Link href="/login" className={`${TEXT_LINK} w-fit`}>
          Back to sign in
        </Link>
      </AuthLinks>
    </>
  )
}
