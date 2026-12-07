import type { Metadata } from 'next'
import Link from 'next/link'
import { redirect } from 'next/navigation'
import { AuthHeading, AuthLinks } from '@/components/auth/auth-frame'
import { TEXT_LINK } from '@/components/auth/fields'
import { LoginForm } from '@/components/auth/login-form'
import { DEFAULT_NEXT, safeNext } from '@/lib/safe-next'
import { first, signedIn } from '@/lib/server/auth'

export const metadata: Metadata = { title: 'Sign in' }

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ next?: string | string[] }> }) {
  const next = safeNext(first((await searchParams).next))
  if (await signedIn()) redirect(next)
  const signup = next === DEFAULT_NEXT ? '/signup' : `/signup?next=${encodeURIComponent(next)}`

  return (
    <>
      <AuthHeading>Welcome back.</AuthHeading>
      <LoginForm next={next} />
      <AuthLinks>
        <Link href="/reset-password" className={`${TEXT_LINK} w-fit`}>
          Forgot your password?
        </Link>
        <Link href={signup} className={`${TEXT_LINK} w-fit`}>
          Create an account
        </Link>
      </AuthLinks>
    </>
  )
}
