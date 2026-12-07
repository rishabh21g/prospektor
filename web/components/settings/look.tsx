/* The dashboard's working look, shared by settings, usage, integrations, admin, leads and the
   share page. Every part is a registry component (Wensity card, badge, progress, table) given
   the look by className: sheet cards, mono eyebrows, ledger tables, status pills, thin bars. */

import * as React from 'react'
import { Badge, type BadgeVariant } from '@/components/wensity/badge'
import { Card as RegistryCard } from '@/components/wensity/card'
import { Progress } from '@/components/wensity/progress'
import { Table as RegistryTable, type TableProps } from '@/components/wensity/table'
import { cn } from '@/lib/utils'

export { TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/wensity/table'

/** Buttons inside become pills. Put it on a screen's root and on each dialog's content. */
export const PILLS = '[&_.wensity-button]:rounded-full'

/** A card on the sheet: raised paper, one hairline, 12px corners. */
export const CARD = 'rounded-float border border-line bg-paper-raised p-5 sm:p-6'

/** A card that holds a table: less padding, so the rows run nearly edge to edge. */
export const TABLE_CARD = 'min-w-0 rounded-float border border-line bg-paper-raised px-2 py-1.5'

/** A screen or section title in the display face. */
export const TITLE = 'font-display text-[1.75rem] leading-9 tracking-[-0.03em] text-ink'

/** A text link in running copy. */
export const LINK = 'text-ink underline decoration-line-strong underline-offset-2 transition-colors duration-200 hover:decoration-ink'

export function Eyebrow({ children, className, as: Tag = 'p', id }: { children: React.ReactNode; className?: string; as?: 'p' | 'span' | 'h2' | 'h3' | 'h4' | 'dt'; id?: string }) {
  return (
    <Tag id={id} className={cn('eyebrow text-ink-3', className)}>
      {children}
    </Tag>
  )
}

/** The Wensity card on the sheet. */
export function Panel({ as, className, ...props }: React.HTMLAttributes<HTMLDivElement> & { as?: 'li' }) {
  const card = <RegistryCard className={cn(CARD, 'overflow-visible', className)} {...props} />
  // A card in a list sits in its own item, so the list keeps its semantics.
  return as === 'li' ? <li className="min-w-0 list-none">{card}</li> : card
}

/** A card with an optional eyebrow and title. */
export function Card({ eyebrow, title, hint, action, className, children, labelledBy }: { eyebrow?: React.ReactNode; title?: React.ReactNode; hint?: React.ReactNode; action?: React.ReactNode; className?: string; children?: React.ReactNode; labelledBy?: string }) {
  const heading = eyebrow || title || hint || action
  return (
    <Panel role="region" aria-labelledby={labelledBy} className={cn('min-w-0 space-y-4', className)}>
      {heading ? (
        <div className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
          <div className="min-w-0 space-y-1">
            {eyebrow ? <Eyebrow>{eyebrow}</Eyebrow> : null}
            {title ? (
              <h3 id={labelledBy} className="font-display text-lg leading-6 tracking-[-0.02em] text-ink">
                {title}
              </h3>
            ) : null}
            {hint ? <p className="max-w-[60ch] text-ink-2">{hint}</p> : null}
          </div>
          {action ? <div className="shrink-0">{action}</div> : null}
        </div>
      ) : null}
      {children}
    </Panel>
  )
}

/** One figure: a 13px caption, a 40px tabular number with a small unit, a quiet line under it. `flag` marks the one that matters. */
export function Stat({ label, value, unit, hint, flag = false, className }: { label: React.ReactNode; value: React.ReactNode; unit?: React.ReactNode; hint?: React.ReactNode; flag?: boolean; className?: string }) {
  return (
    <div className={cn('min-w-0 space-y-1 px-5 py-4', className)}>
      <dt className="text-[0.8125rem] leading-5 text-ink-2">{label}</dt>
      <dd className={cn('tabular font-display text-[2.5rem] leading-[2.75rem] tracking-[-0.03em]', flag ? 'text-flag-text' : 'text-ink')}>
        {value}
        {unit ? <span className="ml-1 text-base tracking-normal text-ink-3">{unit}</span> : null}
      </dd>
      {hint ? <dd className="text-[0.8125rem] leading-5 text-ink-3">{hint}</dd> : null}
    </div>
  )
}

/** Stat tiles joined on one Wensity card, split by vertical hairlines (stacked hairlines on a phone). */
export function StatStrip({ children, className, label }: { children: React.ReactNode; className?: string; label?: string }) {
  return (
    <RegistryCard className={cn('overflow-hidden rounded-float border border-line bg-paper-raised', className)}>
      <dl aria-label={label} className="grid divide-line max-sm:divide-y sm:auto-cols-fr sm:grid-flow-col sm:divide-x">
        {children}
      </dl>
    </RegistryCard>
  )
}

/** One labelled bar, as in a before-and-after: label at the left, the bar, the figure in mono at the right. */
export function BarRow({ label, value, max, figure, flag = false, hint }: { label: React.ReactNode; value: number; max: number; figure: React.ReactNode; flag?: boolean; hint?: React.ReactNode }) {
  const percent = max > 0 ? Math.min(100, (value / max) * 100) : 0
  return (
    <div className="grid grid-cols-[minmax(6rem,10rem)_1fr_auto] items-center gap-x-4 gap-y-0.5 py-1.5">
      <span className="min-w-0 truncate text-[0.8125rem] text-ink-2">{label}</span>
      <Progress
        value={Math.max(percent, value > 0 ? 1 : 0)}
        size="sm"
        aria-hidden="true"
        className={cn('[&>div]:h-2 [&>div]:rounded-sm [&>div]:bg-line [&>div]:ring-0 [&>div>div]:rounded-sm [&>div>div]:shadow-none', flag ? '[&>div>div]:bg-flag' : '[&>div>div]:bg-ink')}
      />
      <span className="tabular text-right font-mono text-[0.8125rem] text-ink">{figure}</span>
      {hint ? <span className="col-start-2 col-end-4 font-mono text-[11px] text-ink-3">{hint}</span> : null}
    </div>
  )
}

export type Mark = 'found' | 'flag' | 'missing'

/** A compact pixel grid: ink squares for found, flag for the notable ones, hollow for missing. The words go in `label`. */
export function PixelGrid({ marks, label, className }: { marks: Mark[]; label: string; className?: string }) {
  return (
    <span role="img" aria-label={label} className={cn('inline-flex flex-wrap gap-[3px]', className)}>
      {marks.map((mark, index) => (
        <span
          key={index}
          className={cn('size-2.5 rounded-[2px]', mark === 'found' ? 'bg-ink' : mark === 'flag' ? 'bg-flag' : 'border border-line-strong bg-transparent')}
        />
      ))}
    </span>
  )
}

export type Tone = 'neutral' | 'flag' | 'verified' | 'caution' | 'danger' | 'info'

const BADGE_VARIANT: Record<Tone, BadgeVariant> = {
  neutral: 'outline',
  flag: 'outline',
  verified: 'success',
  caution: 'warning',
  danger: 'danger',
  info: 'info',
}

/* Outline only: the pill is a hairline and words, never a filled block. */
const PILL_TONE: Record<Tone, string> = {
  neutral: 'border-line-strong text-ink-2',
  flag: 'border-flag/60 bg-flag/[0.07] text-flag-text',
  verified: 'border-verified/45 text-verified',
  caution: 'border-caution/45 text-caution',
  danger: 'border-danger/45 text-danger',
  info: 'border-info/45 text-info',
}

const DOT_TONE: Record<Tone, string> = {
  neutral: 'bg-ink-3',
  flag: 'bg-flag',
  verified: 'bg-verified',
  caution: 'bg-caution',
  danger: 'bg-danger',
  info: 'bg-info',
}

/** A state in words, in a Wensity badge drawn as a 1px pill. The dot repeats the tone; the words carry the meaning. */
export function StatusPill({ tone = 'neutral', dot = true, mono = false, className, children, ...props }: { tone?: Tone; dot?: boolean; mono?: boolean } & React.HTMLAttributes<HTMLElement>) {
  return (
    <Badge
      variant={BADGE_VARIANT[tone]}
      size="sm"
      radius="pill"
      leftIcon={dot ? <span aria-hidden="true" className={cn('block size-1.5 rounded-full', DOT_TONE[tone])} /> : undefined}
      className={cn('bg-transparent text-xs font-normal', tone === 'neutral' && 'text-ink-3', mono && 'font-mono text-[11px]', PILL_TONE[tone], className)}
      {...props}
    >
      {children}
    </Badge>
  )
}

/** A key, an id or a hint in a quiet mono pill. */
export function MonoChip({ className, children }: { className?: string; children: React.ReactNode }) {
  return (
    <StatusPill dot={false} mono className={className}>
      {children}
    </StatusPill>
  )
}

/** A source, a field or an id: mono on a faint tinted rect, as code reads. `dot` adds a found or verified mark. */
export function CodeChip({ dot, className, children, ...props }: { dot?: 'found' | 'verified' } & React.HTMLAttributes<HTMLElement>) {
  return (
    <Badge
      variant="outline"
      size="sm"
      radius="sm"
      leftIcon={dot ? <span aria-hidden="true" className={cn('block size-1.5 rounded-full', dot === 'verified' ? 'bg-verified' : 'bg-flag')} /> : undefined}
      className={cn('h-[1.375rem] border-line bg-paper-sunk px-1.5 font-mono text-[11px] font-normal text-ink-2', className)}
      {...props}
    >
      {children}
    </Badge>
  )
}

/** The Wensity progress bar, thinned: flag fill on a hairline track, the percentage (0 to 100) in mono at the right. */
export function ThinProgress({ value, label, className }: { value: number; label: string; className?: string }) {
  const percent = Math.round(Math.min(100, Math.max(0, value)))
  return (
    <div className={cn('flex items-center gap-2', className)}>
      <Progress value={percent} size="sm" label={label} className="min-w-0 flex-1 [&>div]:h-1 [&>div]:bg-line [&>div]:ring-0 [&>div>div]:bg-flag [&>div>div]:shadow-none" />
      <span aria-hidden="true" className="tabular w-9 shrink-0 text-right font-mono text-[11px] text-ink-2">
        {percent}%
      </span>
    </div>
  )
}

/** The row a list is on (hovered, open, picked): a 2px flag border with 10px corners and a faint flag tint. */
export const ROW_ON = 'rounded-[10px] bg-flag/[0.05] outline outline-2 -outline-offset-2 outline-flag'

/* Rows divide with one hairline and mark the hovered one with a flag outline. Separate borders,
   so a row can take rounded corners; the dividers move onto the cells. */
export const LEDGER = cn(
  'rounded-none border-0 bg-transparent shadow-none [box-shadow:none]',
  '[&_table]:border-separate [&_table]:border-spacing-0',
  '[&_th]:eyebrow [&_th]:h-9 [&_th]:border-b [&_th]:border-line [&_th]:px-3 [&_th]:text-ink-3 [&_th]:tracking-[0.12em]',
  '[&_td]:h-10 [&_td]:border-b [&_td]:border-line [&_td]:px-3 [&_td]:py-2 [&_td]:text-[0.8125rem] [&_td]:leading-5',
  '[&_tbody_tr:last-child_td]:border-b-0',
  '[&_tbody_tr]:rounded-[10px] [&_tbody_tr:hover]:bg-flag/[0.05] [&_tbody_tr:hover]:outline [&_tbody_tr:hover]:outline-2 [&_tbody_tr:hover]:-outline-offset-2 [&_tbody_tr:hover]:outline-flag',
  '[&_thead_tr:hover]:bg-transparent',
)

/** The registry table in the ledger look. Put it in a card, or straight on the sheet. */
export function Table({ className, ...props }: TableProps) {
  return <RegistryTable className={cn(LEDGER, className)} {...props} />
}
