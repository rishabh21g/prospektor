import { Badge } from '@/components/wensity/badge'
import { Progress } from '@/components/wensity/progress'
import { isTerminal } from '@/lib/search-events'
import { stateWord } from '@/lib/search-story'
import type { Search } from '@/lib/types/api'
import { cn } from '@/lib/utils'

export type StatusTone = 'running' | 'muted' | 'caution' | 'danger'

const TONE: Record<StatusTone, { badge: string; dot: string }> = {
  running: { badge: 'border-flag/60 bg-flag-wash text-flag-text', dot: 'bg-flag' },
  muted: { badge: 'border-line-strong bg-transparent text-ink-2', dot: 'bg-ink-3' },
  caution: { badge: 'border-caution/45 bg-transparent text-caution', dot: 'bg-caution' },
  danger: { badge: 'border-danger/45 bg-transparent text-danger', dot: 'bg-danger' },
}

/** A Wensity badge as the dashboard's status pill: outlined, 12px, a leading dot; the accent while something runs. */
export function StatusBadge({ tone, children, className }: { tone: StatusTone; children: React.ReactNode; className?: string }) {
  return (
    <Badge
      variant="outline"
      size="sm"
      leftIcon={<span aria-hidden="true" className={cn('size-1.5 rounded-full', TONE[tone].dot)} />}
      className={cn('text-xs', TONE[tone].badge, className)}
    >
      {children}
    </Badge>
  )
}

export function toneOf(search: Pick<Search, 'status' | 'error_code'>): StatusTone {
  if (!isTerminal(search.status)) return 'running'
  if (search.status === 'failed') return 'danger'
  if (search.status === 'partial' && search.error_code !== 'cancelled') return 'caution'
  return 'muted'
}

/** A search's state word in a status badge. */
export function SearchStatusPill({ search, sent = false, className }: { search: Pick<Search, 'status' | 'error_code'>; sent?: boolean; className?: string }) {
  return (
    <StatusBadge tone={toneOf(search)} className={className}>
      {stateWord(search, sent)}
    </StatusBadge>
  )
}

/** Wensity's progress bar, thin, with the accent fill on a line track and its percentage in mono to the right. */
export function Meter({ percent, label, className }: { percent?: number; label: string; className?: string }) {
  const known = typeof percent === 'number'
  return (
    <span className={cn('flex items-center gap-3', className)}>
      <Progress
        value={known ? percent : undefined}
        indeterminate={!known}
        size="sm"
        tone="brand"
        label={label}
        // The fill is the control colour: point it at the accent, and the track at the line.
        className="min-w-0 flex-1 [--primitive-control-solid:var(--flag)] [&>div:last-child]:h-1 [&>div:last-child]:bg-line"
      />
      <span aria-hidden="true" className="w-9 shrink-0 text-right font-mono text-xs tabular text-ink-2">
        {known ? `${percent}%` : '··'}
      </span>
    </span>
  )
}
