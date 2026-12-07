'use client'

import Link from 'next/link'
import { Coins } from '@phosphor-icons/react'
import { Progress } from '@/components/wensity/progress'
import { useCredits, useMeta } from '@/lib/client/queries/session'
import { cn } from '@/lib/utils'
import { USAGE_HREF } from './nav'

const count = new Intl.NumberFormat('en')

/** The balance as a mono readout and a thin meter against the starting grant; links to usage. */
export function CreditBalance({ collapsed = false, onNavigate }: { collapsed?: boolean; onNavigate?: () => void }) {
  const credits = useCredits()
  const { signup_credits: scale } = useMeta()
  if (!credits) return null

  const { balance } = credits
  const fraction = scale > 0 ? Math.min(1, balance / scale) : 1
  const label = `${count.format(balance)} credits left. See usage`

  return (
    <Link
      href={USAGE_HREF}
      onClick={onNavigate}
      aria-label={label}
      title={collapsed ? `${count.format(balance)} credits` : undefined}
      data-testid="credit-balance"
      className={cn(
        'group block rounded-control text-ink-2 transition-colors duration-[var(--dur-move)] hover:text-ink',
        collapsed ? 'grid size-10 place-items-center hover:bg-paper-raised' : 'px-3 py-2',
      )}
    >
      {collapsed ? (
        <Coins aria-hidden="true" className="size-[18px]" />
      ) : (
        <>
          <span className="flex items-baseline justify-between gap-2">
            <span className="eyebrow text-stone">Credits</span>
            <span className="font-mono text-[13px] tabular text-ink">{count.format(balance)}</span>
          </span>
          <Progress
            aria-hidden="true"
            value={Math.round(fraction * 100)}
            size="sm"
            tone="brand"
            // The accent fill on a line track, 2px tall.
            className="mt-2 [--primitive-control-solid:var(--flag)] [&>div:last-child]:h-0.5 [&>div:last-child]:bg-line-strong"
          />
        </>
      )}
    </Link>
  )
}
