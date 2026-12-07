'use client'

import { HERO_RECORDS } from './content'
import { useInViewFlag } from './use-in-view-flag'

// Enough lines to fill a tall screen twice over, so the loop's seam never shows.
const LINES = Array.from({ length: 48 }, (_, index) => HERO_RECORDS[(index * 5) % HERO_RECORDS.length]!)

function Block() {
  return (
    <div>
      {LINES.map((line, index) => (
        <p key={index} className="whitespace-nowrap" style={{ paddingLeft: `${(index * 37) % 120}px` }}>
          {line}
        </p>
      ))}
    </div>
  )
}

/** Example records drifting upward behind the hero. Paused off screen; still under reduced motion. */
export function HeroRecords() {
  const [ref, inView] = useInViewFlag<HTMLDivElement>({ once: false })
  return (
    <div
      ref={ref}
      aria-hidden="true"
      data-paused={!inView}
      className="lp-records pointer-events-none absolute inset-0 -z-10 select-none overflow-hidden font-mono text-[11px] leading-[22px] text-cream/[0.09]"
    >
      <div className="lp-records-track">
        <Block />
        <Block />
      </div>
    </div>
  )
}
