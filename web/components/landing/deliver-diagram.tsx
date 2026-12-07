'use client'

/* Three ways out of a list, joined to where it lands by Magic UI's animated beams. Each route's
   end and the result card carry a zero-size anchor, so the beams follow the layout as it wraps. */

import { createRef, useMemo, useRef, type RefObject } from 'react'
import { Check } from '@phosphor-icons/react'
import { useReducedMotion } from 'motion/react'
import { ProviderIcon } from '@/components/brand/provider-icon'
import { AnimatedBeam } from '@/components/ui/animated-beam'
import { cn } from '@/lib/utils'
import { DELIVER_RESULT, DELIVER_ROUTES } from './content'
import { StatusPill } from './mock'

const PINE = '#001c16'
const FLAME = '#ed5126'

function Route({ route, anchor }: { route: (typeof DELIVER_ROUTES)[number]; anchor: RefObject<HTMLSpanElement | null> }) {
  return (
    <li className="relative pl-10">
      {/* The turn from the rail into this route's line. */}
      <span aria-hidden="true" className="absolute left-5 top-0 h-[3.25rem] w-5 rounded-bl-[10px] border-b border-l border-line-strong" />
      <p className="flex flex-wrap items-baseline gap-x-3">
        <span className="text-[1.375rem] tracking-[-0.02em] text-ink">{route.title}</span>
        <span className="text-sm text-ink-2">{route.caption}</span>
      </p>
      <div className="mt-2 flex items-center gap-2">
        <span aria-hidden="true" className="h-px min-w-6 flex-1 bg-line-strong" />
        {route.chips.map((chip) => (
          <span key={chip.label} className={cn('lp-code text-[12px]', chip.live && 'outline outline-1 outline-flag')}>
            {chip.icon ? <ProviderIcon id={chip.icon} className="size-3.5" /> : null}
            {chip.label}
          </span>
        ))}
        <span ref={anchor} aria-hidden="true" className="size-1.5 shrink-0 bg-flag" />
      </div>
    </li>
  )
}

export function DeliverDiagram() {
  const containerRef = useRef<HTMLDivElement>(null)
  const cardRef = useRef<HTMLSpanElement>(null)
  const ends = useMemo(() => DELIVER_ROUTES.map(() => createRef<HTMLSpanElement>()), [])
  const reduced = useReducedMotion() ?? false

  return (
    <figure aria-label="Example: a list of invented businesses, sent three ways" ref={containerRef} className="relative grid gap-8 xl:grid-cols-[minmax(0,1fr)_13rem] xl:items-center xl:gap-16">
      <div className="relative">
        <p className="flex items-center gap-3 text-sm text-ink">
          <span className="flex size-10 items-center justify-center rounded-full border border-line-strong">
            <Check aria-hidden="true" className="size-4" />
          </span>
          Your list, 1,469 businesses
        </p>
        <ul className="mt-1 space-y-6">
          {DELIVER_ROUTES.map((route, index) => (
            <Route key={route.title} route={route} anchor={ends[index]!} />
          ))}
        </ul>
      </div>
      <div className="lp-tone-pine relative rounded-[12px] p-5 shadow-float-2">
        <span ref={cardRef} aria-hidden="true" className="absolute left-0 top-1/2 size-0" />
        <StatusPill tone="found">{DELIVER_RESULT.title}</StatusPill>
        <p className="mt-4 font-display text-[1.375rem] leading-7 tracking-[-0.03em] text-ink">
          {DELIVER_RESULT.lead}
          <br />
          {DELIVER_RESULT.tail}
        </p>
        <p className="mt-4 text-[13px] text-ink-2">{DELIVER_RESULT.note}</p>
      </div>
      {ends.map((end, index) => (
        <AnimatedBeam
          key={index}
          containerRef={containerRef}
          fromRef={end}
          toRef={cardRef}
          curvature={(1 - index) * 24}
          pathColor={PINE}
          pathOpacity={0.35}
          pathWidth={1}
          duration={1.6}
          delay={0.3 + index * 0.15}
          repeat={0}
          gradientStartColor={reduced ? 'transparent' : FLAME}
          gradientStopColor={reduced ? 'transparent' : FLAME}
          className="max-xl:hidden"
        />
      ))}
    </figure>
  )
}
