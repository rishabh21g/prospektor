'use client'

/* Waiting on the server, said one way on every screen (screens.md §2): what is there stays and
   dims, with a thin bar above it. A button that is working uses the Wensity Button's `loading`. */

import { Progress } from '@/components/wensity/progress'
import { cn } from '@/lib/utils'

/** The classes of content that may be an older answer: 60% while it is. */
export const dimmed = (active: boolean) => cn('transition-opacity duration-[var(--dur-instant)]', active && 'opacity-60')

/**
 * The 2px indeterminate bar. It takes no room: the parent is `relative` (or a zero-height sticky
 * strip) and the bar lies over its top edge. With reduced motion it is a still mark, not a sweep.
 */
export function RefreshBar({ active, label = 'Updating', className }: { active: boolean; label?: string; className?: string }) {
  if (!active) return null
  return <Progress indeterminate size="sm" tone="neutral" label={label} className={cn('pointer-events-none absolute inset-x-0 top-0 [&>div]:h-0.5 [&>div]:rounded-none', className)} />
}

/** Refreshing: the children stay, dimmed, under the bar. No layout shift, and nothing is disabled. */
export function Refreshing({ active, label, className, children }: { active: boolean; label?: string; className?: string; children: React.ReactNode }) {
  return (
    <div className={cn('relative', className)} aria-busy={active || undefined}>
      <RefreshBar active={active} label={label} className="-top-px" />
      <div className={dimmed(active)}>{children}</div>
    </div>
  )
}
