'use client'

import { useId, useState } from 'react'
import { WarningCircle, Eye, EyeSlash } from '@phosphor-icons/react'
import { Field } from '@/components/wensity/field'
import { Input, type InputProps } from '@/components/wensity/input'
import { cn } from '@/lib/utils'

interface TextFieldProps extends Omit<InputProps, 'label' | 'hint' | 'error' | 'inputSize'> {
  ref?: React.Ref<HTMLInputElement>
  label: string
  /** One line under the field, stated before typing; replaced by the error. */
  hint?: string
  error?: React.ReactNode
}

/** Label above, 36px control (44px on phones), hint or error beneath. */
export function TextField({ label, hint, error, className, children, ...props }: TextFieldProps & { children?: React.ReactNode }) {
  const hintId = useId()
  return (
    <Field label={label} error={error}>
      <div className="relative">
        <Input
          aria-describedby={hint && !error ? hintId : undefined}
          className={className}
          inputClassName="max-sm:text-base"
          {...props}
        />
        {children}
      </div>
      {hint && !error ? (
        <p id={hintId} className="type-hint mt-1.5 text-ink-2">
          {hint}
        </p>
      ) : null}
    </Field>
  )
}

/** A password field with a show/hide button that is a real, labelled control. */
export function PasswordField(props: Omit<TextFieldProps, 'type'>) {
  const [shown, setShown] = useState(false)
  return (
    <TextField type={shown ? 'text' : 'password'} inputClassName="pr-11 max-sm:text-base" {...props}>
      <button
        type="button"
        onClick={() => setShown((value) => !value)}
        aria-label={shown ? 'Hide password' : 'Show password'}
        aria-pressed={shown}
        className="absolute right-1 top-1/2 grid size-7 -translate-y-1/2 cursor-pointer place-items-center rounded-sm text-ink-3 transition-colors duration-[var(--dur-instant)] hover:text-ink max-sm:size-9"
      >
        {shown ? <EyeSlash aria-hidden="true" className="size-4" /> : <Eye aria-hidden="true" className="size-4" />}
      </button>
    </TextField>
  )
}

/** The one message above a form. Status is never colour alone: an icon and words. */
export function FormMessage({ tone = 'danger', children }: { tone?: 'danger' | 'neutral'; children: React.ReactNode }) {
  return (
    <p
      role={tone === 'danger' ? 'alert' : 'status'}
      className={cn('flex items-start gap-2', tone === 'danger' ? 'text-danger' : 'text-ink-2')}
    >
      {tone === 'danger' ? <WarningCircle aria-hidden="true" className="mt-[3px] size-4 shrink-0" /> : null}
      <span>{children}</span>
    </p>
  )
}

/** A text link inside the auth column: ink, underlined, never magenta. */
export const TEXT_LINK = 'font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink'
