import { cn } from '@/lib/utils'

/** The mark: a P whose bowl is the search radius around a place, its stem the surveyor's stake,
    with one found business on the radius. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" aria-hidden="true" className={cn('size-6 shrink-0', className)}>
      <path d="M6.1 2v20" stroke="var(--ink)" strokeWidth="2.2" />
      <circle cx="12.6" cy="9.6" r="6.5" stroke="var(--ink)" strokeWidth="2.2" />
      <circle cx="12.6" cy="9.6" r="1.6" fill="var(--ink)" />
      <circle cx="17.2" cy="5" r="3.1" fill="var(--flag)" stroke="var(--paper)" strokeWidth="1.6" />
    </svg>
  )
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={cn('inline-flex items-center gap-2 font-serif text-[1.375rem] leading-none tracking-[-0.01em] text-ink', className)}>
      <Mark />
      <span>Prospektor</span>
    </span>
  )
}
