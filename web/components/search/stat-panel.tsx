'use client'

import type { Icon } from '@phosphor-icons/react'
import { CARD } from '@/components/shell/states'
import { NumberTicker } from '@/components/ui/number-ticker'
import { Card } from '@/components/wensity/card'
import { count } from '@/lib/format'
import { cn } from '@/lib/utils'

export interface Stat {
  label: string
  icon?: Icon
  value?: number | null
  unit?: string
  caption?: string
  /** The one number worth noticing, in the accent. */
  flag?: boolean
}

/** Stat tiles joined in one Wensity card, hairlines between them: a 13px label, the number with a small unit, a caption.
    Live numbers run on Magic UI's ticker; it prints its first value unformatted, so still ones are written with `count`. */
export function StatPanel({ stats, label, live = false, className }: { stats: Stat[]; label: string; live?: boolean; className?: string }) {
  return (
    <Card className={cn(CARD, className)}>
      <dl aria-label={label} className={cn('grid grid-cols-2 gap-px bg-line', stats.length > 3 ? 'lg:grid-cols-4' : 'sm:grid-cols-3')}>
        {stats.map((stat) => (
          <div key={stat.label} className="flex flex-col bg-paper-raised px-5 py-5">
            <dt className="flex items-center gap-1.5 text-[13px] text-ink-2">
              {stat.icon ? <stat.icon aria-hidden="true" className="size-4 shrink-0 text-ink-3" /> : null}
              {stat.label}
            </dt>
            <dd className={cn('order-none mt-2 text-[2.5rem] font-normal leading-[2.75rem] tracking-[-0.04em] tabular', stat.flag ? 'text-flag-text' : 'text-ink')}>
              {typeof stat.value !== 'number' ? (
                <span className="text-ink-3">–</span>
              ) : live ? (
                <NumberTicker value={stat.value} startValue={stat.value} className="tracking-[-0.04em] text-inherit" />
              ) : (
                count(stat.value)
              )}
              {typeof stat.value === 'number' && stat.unit ? <span className={cn('ml-1 text-base tracking-normal', stat.flag ? 'text-flag-text' : 'text-ink-2')}>{stat.unit}</span> : null}
            </dd>
            {stat.caption ? <dd className="mt-1 text-[13px] text-ink-3">{stat.caption}</dd> : null}
          </div>
        ))}
      </dl>
    </Card>
  )
}
