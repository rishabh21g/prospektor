'use client'

import { forwardRef, useId } from 'react'
import { IconRefresh } from '@tabler/icons-react'
import { Alert } from '@/components/wensity/alert'
import { Badge, type BadgeVariant } from '@/components/wensity/badge'
import { Button, type ButtonProps } from '@/components/wensity/button'
import { CopyButton } from '@/components/osui/copy-button'
import type { ApiError, JobStatus } from '@/lib/app/api'
import { PROVENANCE_LABEL, type Provenance } from '@/lib/app/format'
import { cn } from '@/lib/utils'

/* The one place raw accent fills a control, as on the landing page: survey cobalt. */
export const ACCENT =
  'border-primary bg-primary text-primary-foreground hover:border-primary hover:bg-primary/85 active:border-primary active:bg-primary/75'

/** The main action of a screen. */
export const PrimaryButton = forwardRef<HTMLButtonElement, ButtonProps>(({ className, ...props }, ref) => (
  <Button ref={ref} className={cn(ACCENT, className)} {...props} />
))
PrimaryButton.displayName = 'PrimaryButton'

export function PageHead({ title, children, actions }: { title: string; children?: React.ReactNode; actions?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3 pb-5">
      <div className="min-w-0">
        <h1 className="heading text-2xl font-semibold text-text-0 sm:text-[1.75rem]">{title}</h1>
        {children ? <p className="mt-1.5 max-w-[68ch] text-sm leading-relaxed text-text-1">{children}</p> : null}
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}

/** A bordered region of a screen. Flat: depth is kept for things that float. */
export function Panel({ className, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return <div className={cn('rounded-lg border border-line bg-card', className)} {...props} />
}

export function PanelTitle({ className, ...props }: React.HTMLAttributes<HTMLHeadingElement>) {
  return <h2 className={cn('text-[13px] font-semibold text-text-0', className)} {...props} />
}

/** A failed request, in the server's own words, with a way to try again. */
export function ErrorPanel({ error, onRetry, title, className }: { error: ApiError; onRetry?: () => void; title?: string; className?: string }) {
  return (
    <Alert
      variant="error"
      className={cn('shadow-none', className)}
      title={title ?? (error.status === 0 ? 'The API did not answer' : 'That did not work')}
      description={error.message}
      action={
        onRetry ? (
          <Button variant="outline" size="sm" onClick={onRetry} leftIcon={<IconRefresh />}>
            Try again
          </Button>
        ) : undefined
      }
    />
  )
}

const STATUS: Record<JobStatus, { label: string; variant: BadgeVariant }> = {
  queued: { label: 'Queued', variant: 'neutral' },
  running: { label: 'Running', variant: 'info' },
  done: { label: 'Done', variant: 'success' },
  failed: { label: 'Failed', variant: 'danger' },
}

export function StatusBadge({ status, className }: { status: JobStatus; className?: string }) {
  const { label, variant } = STATUS[status] ?? { label: status, variant: 'neutral' as const }
  return (
    <Badge variant={variant} size="sm" radius="sm" dot pulseDot={status === 'running'} className={cn('h-[22px] px-2', className)}>
      {label}
    </Badge>
  )
}

/* Dataset values stay quiet; anything the crawl touched carries colour. The same
   three tones as the landing page's SourceTag, without a tooltip per row. */
const PROVENANCE_TONE: Record<Provenance, string> = {
  overture: 'border-line text-text-1',
  'overture+site': 'border-primary-text/45 bg-primary-text/10 text-primary-text',
  page: 'border-strike/70 bg-strike/20 text-text-0',
}

const PROVENANCE_SHORT: Record<Provenance, string> = {
  overture: 'dataset',
  'overture+site': 'dataset + site',
  page: 'site',
}

export function ProvenanceMark({ kind, className }: { kind: Provenance; className?: string }) {
  return (
    <span
      title={PROVENANCE_LABEL[kind]}
      className={cn('readout inline-flex h-[18px] shrink-0 items-center rounded-sm border px-1 text-[10.5px] leading-none', PROVENANCE_TONE[kind], className)}
    >
      {PROVENANCE_SHORT[kind]}
    </span>
  )
}

/** The Open Source UI copy button, cut down to sit beside a value. */
export function CopyValue({ value, label = 'Copy', className }: { value: string; label?: string; className?: string }) {
  return (
    <CopyButton
      value={value}
      label={label}
      aria-label={`${label}: ${value.length > 60 ? `${value.slice(0, 60)}...` : value}`}
      className={cn('h-7 shrink-0 gap-1.5 rounded-md px-2 text-xs shadow-none active:shadow-none', className)}
    />
  )
}

const FIELD =
  'w-full rounded-[var(--primitive-radius-control)] border border-line bg-surface-0 px-3.5 py-2.5 text-sm leading-relaxed text-text-0 outline-none transition-[border-color,box-shadow] duration-150 placeholder:text-[var(--primitive-text-placeholder)] hover:border-[color-mix(in_srgb,var(--foreground)_14%,transparent)] focus-visible:border-[color-mix(in_srgb,var(--foreground)_24%,transparent)] focus-visible:ring-2 focus-visible:ring-[var(--primitive-ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] disabled:cursor-not-allowed disabled:opacity-45'

interface TextAreaProps extends React.TextareaHTMLAttributes<HTMLTextAreaElement> {
  label: string
  hint?: React.ReactNode
  error?: React.ReactNode
}

/** A multi-line field that matches the Wensity input (the registry has no textarea). */
export function TextArea({ label, hint, error, id, className, ...props }: TextAreaProps) {
  const reactId = useId()
  const fieldId = id ?? `textarea-${reactId}`
  const noteId = `${fieldId}-note`
  return (
    <div className="flex w-full flex-col gap-1.5">
      <label htmlFor={fieldId} className="text-[13px] font-medium leading-none tracking-[-0.01em] text-text-0">
        {label}
      </label>
      <textarea
        id={fieldId}
        aria-invalid={error ? true : undefined}
        aria-describedby={error || hint ? noteId : undefined}
        className={cn(FIELD, 'min-h-24 resize-y', error && 'border-[var(--primitive-destructive-border)]', className)}
        {...props}
      />
      {error ? (
        <p id={noteId} className="text-[12px] leading-[1.45] text-destructive">
          {error}
        </p>
      ) : hint ? (
        <p id={noteId} className="text-[12px] leading-[1.45] text-text-1">
          {hint}
        </p>
      ) : null}
    </div>
  )
}
