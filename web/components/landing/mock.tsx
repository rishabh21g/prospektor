/* The product mocks, composed from the registry parts (wensity tabs, badge and progress, Magic UI's
   number ticker). They read the section's tokens, so the same mock sits on pine or on sheet. */

import type { CSSProperties, ReactNode } from 'react'
import { NumberTicker } from '@/components/ui/number-ticker'
import { Badge } from '@/components/wensity/badge'
import { Progress } from '@/components/wensity/progress'
import { Tabs, TabsList, TabsTrigger } from '@/components/wensity/tabs'
import { cn } from '@/lib/utils'

export function MockCard({ label, children, className }: { label: string; children: ReactNode; className?: string }) {
  return (
    <figure aria-label={label} className={cn('min-w-0', className)}>
      {children}
    </figure>
  )
}

/** The screen's tab row with a note on the right. Only the first tab is part of the example. */
export function MockTabs({ tabs, meta }: { tabs: string[]; meta?: string }) {
  return (
    <div className="flex items-end justify-between gap-4 border-b border-line">
      <Tabs variant="underline" size="lg" defaultValue={tabs[0]}>
        <TabsList aria-label="Example tabs" className="gap-4 border-0">
          {tabs.map((tab, index) => (
            <TabsTrigger key={tab} value={tab} disabled={index > 0} className="h-12 px-0.5 text-base font-normal data-disabled:opacity-60 [&>span:last-child]:bg-flag">
              {tab}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      {meta ? <p className="truncate pb-3 text-sm text-ink-2 max-sm:hidden">{meta}</p> : null}
    </div>
  )
}

export interface Stat {
  label: string
  value: number
  suffix?: string
  note?: string
  highlight?: boolean
}

/** Stat tiles joined in one panel with dividers between them; numbers count up once in view. */
export function StatPanel({ stats, className }: { stats: readonly Stat[]; className?: string }) {
  return (
    <div className={cn('grid grid-cols-3 divide-x divide-line-strong overflow-hidden rounded-[10px] bg-[color-mix(in_oklab,var(--ink)_5%,transparent)]', className)}>
      {stats.map((stat) => (
        <div key={stat.label} className="min-w-0 px-3 py-4 sm:px-5">
          <p className="truncate text-[13px] text-ink-2">{stat.label}</p>
          <p className={cn('mt-2 font-sans text-[1.75rem] font-normal leading-none tracking-[-0.03em] sm:text-[2.5rem]', stat.highlight ? 'text-flag' : 'text-ink')}>
            <NumberTicker value={stat.value} className="tracking-[-0.03em] text-current" />
            {stat.suffix ? <span className="ml-0.5 text-lg">{stat.suffix}</span> : null}
          </p>
          {stat.note ? <p className="mt-2 truncate text-[13px] text-ink-2">{stat.note}</p> : null}
        </div>
      ))}
    </div>
  )
}

export type PillTone = 'found' | 'watch'

/** Wensity's badge with a dot: flame for what was found, quiet for the rest. */
export function StatusPill({ tone, children }: { tone: PillTone; children: ReactNode }) {
  return (
    <Badge
      variant="outline"
      size="sm"
      dot
      className={cn('h-6 px-2 font-normal', tone === 'found' ? 'border-flag/50 bg-flag/10 text-flag-text' : 'border-line-strong text-ink-2')}
      style={{ '--foreground': tone === 'found' ? 'var(--flag)' : 'var(--ink-3)' } as CSSProperties}
    >
      {children}
    </Badge>
  )
}

/** A thin flame bar (wensity's progress) and its right-aligned figure. */
export function MeterCell({ label, share }: { label: string; share: number }) {
  return (
    <div className="flex w-36 shrink-0 items-center gap-3 max-sm:hidden">
      <Progress value={share} size="sm" tone="brand" label={label} className="lp-flame-bar flex-1" />
      <span className="tabular w-9 text-right text-sm text-ink-2">{share}%</span>
    </div>
  )
}

export type Square = 'dark' | 'flame' | 'empty'

/** A grid of squares, one per business: the results motif. Decorative; the figures say it in words. */
export function PixelGrid({ squares, className }: { squares: Square[]; className?: string }) {
  return (
    <div aria-hidden="true" className={cn('grid grid-cols-16 gap-[3px]', className)}>
      {squares.map((square, index) => (
        <span
          key={index}
          className={cn(
            'aspect-square rounded-[2px]',
            square === 'dark' && 'bg-ink/85',
            square === 'flame' && 'bg-flag',
            square === 'empty' && 'border border-line-strong',
          )}
        />
      ))}
    </div>
  )
}

export function Legend({ items }: { items: { square: Square; label: string }[] }) {
  return (
    <ul className="mt-4 flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-ink-2">
      {items.map((item) => (
        <li key={item.label} className="inline-flex items-center gap-1.5">
          <PixelGrid squares={[item.square]} className="w-2.5 grid-cols-1" />
          {item.label}
        </li>
      ))}
    </ul>
  )
}
