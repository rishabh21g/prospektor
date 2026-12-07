'use client'

import { useRef, useState } from 'react'
import { Button } from '@/components/wensity/button'
import { signIn } from '@/lib/client/auth'
import { emailProblem } from '@/lib/validate'
import { FormMessage, PasswordField, TextField } from './fields'
import { useAuthForm } from './use-auth-form'
import { loadPage } from '@/lib/client/navigate'

type Errors = { email?: string; password?: string }

export function LoginForm({ next }: { next: string }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<Errors>({})
  const emailRef = useRef<HTMLInputElement>(null)
  const passwordRef = useRef<HTMLInputElement>(null)
  const { pending, message, locked, run } = useAuthForm('login')

  async function onSubmit(event: React.FormEvent) {
    event.preventDefault()
    // Sign-in does not judge the password's shape: old passwords may predate today's rules.
    const found: Errors = { email: emailProblem(email) ?? undefined, password: password ? undefined : 'Enter your password.' }
    setErrors(found)
    if (found.email) return emailRef.current?.focus()
    if (found.password) return passwordRef.current?.focus()

    const problem = await run(async () => {
      await signIn({ email: email.trim(), password })
      loadPage(next)
    })
    if (!problem) return
    setErrors(problem.fields)
    // Wrong credentials: back to the password, selected, ready to retype.
    passwordRef.current?.focus()
    passwordRef.current?.select()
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
          autoComplete="username"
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
          error={errors.email}
        />
        <PasswordField
          ref={passwordRef}
          label="Password"
          name="password"
          autoComplete="current-password"
          value={password}
          disabled={locked}
          onChange={(event) => {
            setPassword(event.target.value)
            if (errors.password) setErrors((current) => ({ ...current, password: undefined }))
          }}
          error={errors.password}
        />
      </div>
      <Button type="submit" loading={pending} disabled={locked} className="max-sm:w-full">
        Sign in
      </Button>
    </form>
  )
}
