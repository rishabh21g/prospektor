import { cn } from '@/lib/utils'

/** The mark: a search radius around a place, with one find on the line. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" fill="none" aria-hidden="true" className={cn('size-6', className)}>
      <rect width="32" height="32" rx="8" fill="var(--primary)" />
      <circle cx="16" cy="16" r="8.5" stroke="var(--primary-foreground)" strokeWidth="1.8" strokeDasharray="3.2 2.6" />
      <circle cx="16" cy="16" r="2" fill="var(--primary-foreground)" />
      <circle cx="22.2" cy="10" r="3" fill="var(--strike)" stroke="var(--primary)" strokeWidth="1.2" />
    </svg>
  )
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={cn('heading inline-flex items-center gap-2 text-lg font-semibold', className)}>
      <Mark />
      <span>prospektor</span>
    </span>
  )
}
