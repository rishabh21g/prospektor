'use client'

import { useRef, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/wensity/button'
import { signUp } from '@/lib/client/auth'
import { emailProblem, newPasswordProblem, PASSWORD_MIN } from '@/lib/validate'
import { FormMessage, PasswordField, TEXT_LINK, TextField } from './fields'
import { useAuthForm } from './use-auth-form'
import { loadPage } from '@/lib/client/navigate'

/** No page exists at this address yet; it is written with the landing page. */
const ACCEPTABLE_USE_HREF = '/acceptable-use'

type Errors = { email?: string; password?: string }

export function SignupForm({ next, loginHref }: { next: string; loginHref: string }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<Errors>({})
  const [taken, setTaken] = useState(false)
  const emailRef = useRef<HTMLInputElement>(null)
  const passwordRef = useRef<HTMLInputElement>(null)
  const { pending, message, locked, run } = useAuthForm('signup')

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault()
    const found: Errors = { email: emailProblem(email) ?? undefined, password: newPasswordProblem(password) ?? undefined }
    setErrors(found)
    setTaken(false)
    if (found.email) return emailRef.current?.focus()
    if (found.password) return passwordRef.current?.focus()

    const problem = await run(async () => {
      await signUp({ email: email.trim(), password, accept_terms: true })
      // A full load, so the server reads the new session cookie.
      loadPage(next)
    })
    if (!problem) return
    setErrors(problem.fields)
    setTaken(problem.offer === 'sign-in')
    if (problem.fields.email) emailRef.current?.focus()
    else if (problem.fields.password) passwordRef.current?.focus()
  }

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-6">
      {message ? <FormMessage>{message}</FormMessage> : null}
      <div className="space-y-4">
        <TextField
          ref={emailRef}
          label="Email"
          type="email"
          name="email"
          autoComplete="email"
          inputMode="email"
          autoCapitalize="none"
          spellCheck={false}
          autoFocus
          value={email}
          disabled={locked}
          onChange={(event) => {
            setEmail(event.target.value)
            if (errors.email) setErrors((current) => ({ ...current, email: undefined }))
          }}
          onBlur={() => email && setErrors((current) => ({ ...current, email: emailProblem(email) ?? undefined }))}
          error={
            errors.email ? (
              taken ? (
                <>
                  {errors.email}{' '}
                  <Link href={loginHref} className={TEXT_LINK}>
                    Sign in
                  </Link>
                </>
              ) : (
                errors.email
              )
            ) : undefined
          }
        />
        <PasswordField
          ref={passwordRef}
          label="Password"
          name="password"
          autoComplete="new-password"
          hint={`At least ${PASSWORD_MIN} characters.`}
          value={password}
          disabled={locked}
          onChange={(event) => {
            setPassword(event.target.value)
            if (errors.password) setErrors((current) => ({ ...current, password: undefined }))
          }}
          onBlur={() => password && setErrors((current) => ({ ...current, password: newPasswordProblem(password) ?? undefined }))}
          error={errors.password}
        />
      </div>
      <div className="space-y-3">
        <Button type="submit" loading={pending} disabled={locked} className="max-sm:w-full">
          Create account
        </Button>
        <p className="type-hint text-ink-2">
          By creating an account you accept the{' '}
          <Link href={ACCEPTABLE_USE_HREF} className="underline decoration-line-strong underline-offset-2 hover:text-ink hover:decoration-ink">
            acceptable-use terms
          </Link>
          .
        </p>
      </div>
    </form>
  )
}
