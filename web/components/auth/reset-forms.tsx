'use client'

import { useRef, useState } from 'react'
import Link from 'next/link'
import { Button, buttonVariants } from '@/components/wensity/button'
import { forgotPassword, resetPassword } from '@/lib/client/auth'
import { DEFAULT_NEXT } from '@/lib/safe-next'
import { emailProblem, newPasswordProblem, PASSWORD_MIN } from '@/lib/validate'
import { FormMessage, PasswordField, TextField } from './fields'
import { useAuthForm } from './use-auth-form'
import { loadPage } from '@/lib/client/navigate'

/** Step one: ask for a link. The answer is the same whether or not the address has an account. */
export function ResetRequestForm() {
  const [email, setEmail] = useState('')
  const [error, setError] = useState<string>()
  const [sent, setSent] = useState(false)
  const emailRef = useRef<HTMLInputElement>(null)
  const { pending, message, locked, run, done } = useAuthForm('forgot')

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault()
    const found = emailProblem(email) ?? undefined
    setError(found)
    if (found) return emailRef.current?.focus()
    const problem = await run(async () => {
      await forgotPassword(email.trim())
      setSent(true)
      done()
    })
    if (problem?.fields.email) setError(problem.fields.email)
  }

  if (sent) {
    return (
      <p role="status" className="text-ink">
        If an account exists for that address, a reset link is on its way.
      </p>
    )
  }

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-6">
      {message ? <FormMessage>{message}</FormMessage> : null}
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
          if (error) setError(undefined)
        }}
        error={error}
      />
      <Button type="submit" loading={pending} disabled={locked} className="max-sm:w-full">
        Send reset link
      </Button>
    </form>
  )
}

/** Step two: the link's token and a new password. Success signs the person in. */
export function ResetPasswordForm({ token }: { token: string }) {
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string>()
  const [expired, setExpired] = useState(false)
  const passwordRef = useRef<HTMLInputElement>(null)
  const { pending, message, locked, run } = useAuthForm('reset')

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault()
    const found = newPasswordProblem(password) ?? undefined
    setError(found)
    if (found) return passwordRef.current?.focus()
    const problem = await run(async () => {
      await resetPassword({ token, password })
      loadPage(DEFAULT_NEXT)
    })
    if (!problem) return
    if (problem.offer === 'new-link') return setExpired(true)
    if (problem.fields.password) {
      setError(problem.fields.password)
      passwordRef.current?.focus()
    }
  }

  if (expired) return <ExpiredLink />

  return (
    <form onSubmit={onSubmit} noValidate className="space-y-6">
      {message ? <FormMessage>{message}</FormMessage> : null}
      <PasswordField
        ref={passwordRef}
        label="New password"
        name="password"
        autoComplete="new-password"
        autoFocus
        hint={`At least ${PASSWORD_MIN} characters.`}
        value={password}
        disabled={locked}
        onChange={(event) => {
          setPassword(event.target.value)
          if (error) setError(undefined)
        }}
        onBlur={() => password && setError(newPasswordProblem(password) ?? undefined)}
        error={error}
      />
      <Button type="submit" loading={pending} disabled={locked} className="max-sm:w-full">
        Save password
      </Button>
    </form>
  )
}

/** A reset link that was used or is too old: say so and offer another. */
export function ExpiredLink() {
  return (
    <div className="space-y-6">
      <FormMessage>This link has expired.</FormMessage>
      <Link href="/reset-password" className={buttonVariants({ className: 'max-sm:w-full' })}>
        Request another link
      </Link>
    </div>
  )
}
