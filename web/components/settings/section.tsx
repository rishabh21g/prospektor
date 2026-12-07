'use client'

/* The parts every settings page is made of, and its shared loading, error and saved states. */

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { Swatch, type Legend } from '@/components/shell/legend'
import { LoadError } from '@/components/shell/states'
import { Button } from '@/components/wensity/button'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { flatMembers, useMembers } from '@/lib/client/queries/settings'
import { askWords, atLeast, reasonWords } from '@/lib/settings'
import { cn } from '@/lib/utils'
import { Eyebrow, PILLS, Panel, TITLE } from './look'

/** A page of settings: its name, one sentence, then its groups as cards. */
export function SettingsPage({ title, says, children }: { title: string; says?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section aria-labelledby="settings-page" className={cn('space-y-6', PILLS)}>
      <div className="space-y-2">
        <Eyebrow>Settings</Eyebrow>
        <h2 id="settings-page" className={TITLE}>
          {title}
        </h2>
        {says ? <p className="max-w-[60ch] text-ink-2">{says}</p> : null}
      </div>
      {children}
    </section>
  )
}

/** One field group on its own card: a heading, an optional line, the controls. */
export function Group({ title, hint, danger = false, legend, children }: { title: string; hint?: React.ReactNode; danger?: boolean; legend?: Legend; children: React.ReactNode }) {
  return (
    <Panel className={cn('min-w-0 space-y-4', danger && 'border-danger/35')}>
      <div className="space-y-1">
        <h3 className={cn('flex items-center gap-2 font-display text-lg leading-6 tracking-[-0.02em]', danger ? 'text-danger' : 'text-ink')}>
          {legend ? <Swatch legend={legend} /> : null}
          {title}
        </h3>
        {hint ? <p className="max-w-[60ch] text-ink-2">{hint}</p> : null}
      </div>
      {children}
    </Panel>
  )
}

/** Skeleton rows shaped like a table; shown only after 150ms. */
export function RowsSkeleton({ rows = 4, label }: { rows?: number; label: string }) {
  return (
    <div role="status" aria-label={label} className="appear-late space-y-2">
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="h-10 animate-pulse rounded-control bg-paper-sunk" />
      ))}
    </div>
  )
}

/** Skeleton lines shaped like a form. */
export function LinesSkeleton({ label }: { label: string }) {
  return (
    <div role="status" aria-label={label} className="appear-late space-y-3">
      <div className="h-4 w-24 animate-pulse rounded-control bg-paper-sunk" />
      <div className="h-9 w-full max-w-sm animate-pulse rounded-control bg-paper-sunk" />
      <div className="h-4 w-32 animate-pulse rounded-control bg-paper-sunk" />
      <div className="h-9 w-full max-w-sm animate-pulse rounded-control bg-paper-sunk" />
    </div>
  )
}

/** A failed load in place of the content: what failed, the request id, "Try again". */
export function QueryError({ what, error, retry }: { what: string; error: unknown; retry: () => void }) {
  const forbidden = error instanceof ApiError && error.status === 403
  if (forbidden) return <Forbidden />
  return (
    <LoadError
      message={`${what} could not be loaded. ${error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE}`}
      requestId={error instanceof ApiError ? error.requestId : null}
      action={
        <Button variant="outline" onClick={retry}>
          Try again
        </Button>
      }
    />
  )
}

/** A page the role cannot use at all, reached by its address. */
export function Forbidden() {
  return (
    <div className="space-y-4 py-8">
      <p className="say text-ink">You do not have access to this page.</p>
      <Link href="/app" className="font-semibold text-ink underline decoration-line-strong underline-offset-4 hover:decoration-ink">
        Go to Home
      </Link>
    </div>
  )
}

/** The line above a page a member can read but not change, naming who can. */
export function AdminsOnly({ what = 'change this' }: { what?: string }) {
  const members = useMembers()
  const admins = flatMembers(members.data).filter((member) => atLeast(member.role, 'admin')).map((member) => member.name || member.email)
  return (
    <p className="rounded-control border border-line bg-paper-sunk px-3 py-2 text-ink-2">
      Only admins can {what}. {askWords(admins)}
    </p>
  )
}

/** "Saved" beside a group's button for two seconds after `at` changes. */
export function Saved({ at }: { at: number | null }) {
  const [shown, setShown] = useState<number | null>(null)
  useEffect(() => {
    if (at === null) return
    const show = window.setTimeout(() => setShown(at), 0)
    const hide = window.setTimeout(() => setShown(null), 2000)
    return () => {
      window.clearTimeout(show)
      window.clearTimeout(hide)
    }
  }, [at])
  return (
    <span role="status" className={cn('text-verified transition-opacity duration-200', shown !== null && shown === at ? 'opacity-100' : 'opacity-0')}>
      {shown !== null && shown === at ? 'Saved' : ''}
    </span>
  )
}

/** An inline error under a field group. */
export function Problem({ children }: { children: React.ReactNode }) {
  return children ? (
    <p role="alert" className="text-danger">
      {children}
    </p>
  ) : null
}

/** A toast for an action the server refused, with the reason in plain words. */
export function useActionFailed() {
  const toasts = useToastManager()
  return (title: string, error: unknown) => toasts.add({ type: 'error', title, description: reasonWords(error) })
}

/** The label and control of a plain form row, for controls Wensity's Field does not wrap. */
export function Labelled({ label, hint, children, htmlFor }: { label: string; hint?: React.ReactNode; children: React.ReactNode; htmlFor?: string }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={htmlFor} className="type-strong block text-ink">
        {label}
      </label>
      {children}
      {hint ? <p className="type-hint text-ink-2">{hint}</p> : null}
    </div>
  )
}
