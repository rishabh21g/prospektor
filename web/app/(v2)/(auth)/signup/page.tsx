import type { Metadata } from 'next'
import Link from 'next/link'
import { redirect } from 'next/navigation'
import { AuthHeading, AuthLinks } from '@/components/auth/auth-frame'
import { FormMessage, TEXT_LINK } from '@/components/auth/fields'
import { SignupForm } from '@/components/auth/signup-form'
import { loginHref, safeNext } from '@/lib/safe-next'
import { first, metaOrNull, signedIn } from '@/lib/server/auth'

export const metadata: Metadata = { title: 'Create your account' }

export default async function SignupPage({ searchParams }: { searchParams: Promise<{ next?: string | string[] }> }) {
  // A new account goes straight to its first search, unless it was on its way somewhere.
  const wanted = first((await searchParams).next)
  const next = wanted ? safeNext(wanted) : '/app/welcome'
  if (await signedIn()) redirect(next)
  const meta = await metaOrNull()
  const signIn = loginHref(next)
  const closed = meta !== null && meta.signup_mode !== 'open'
  // What signing up gives, said before the form is filled: the starting credits and when they arrive.
  const starting = meta && !closed && meta.signup_credits > 0
    ? ` You start with ${meta.signup_credits.toLocaleString('en')} credits${meta.email_verification_required ? ' once you confirm your email' : ''}, enough for your first lists.`
    : ''

  return (
    <>
      <AuthHeading lead={`Email and a password. You can add your team later.${starting}`}>Create your account.</AuthHeading>
      {closed ? (
        <FormMessage tone="neutral">
          {meta.signup_mode === 'invite_only'
            ? 'New accounts are by invitation at the moment. Open the link in your invitation to join.'
            : 'New accounts cannot be created at the moment.'}
        </FormMessage>
      ) : (
        <SignupForm next={next} loginHref={signIn} />
      )}
      <AuthLinks>
        <p>
          Already have an account?{' '}
          <Link href={signIn} className={TEXT_LINK}>
            Sign in
          </Link>
        </p>
      </AuthLinks>
    </>
  )
}
