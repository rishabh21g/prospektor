'use client'

import { useEffect, useRef, useState } from 'react'
import { cn } from '@/lib/utils'
import { STEPS } from './content'

type StepId = (typeof STEPS)[number]['id']

/** The step whose section crosses the middle band of the screen. */
function useActiveStep(): StepId | null {
  const [active, setActive] = useState<StepId | null>(null)

  useEffect(() => {
    const sections = STEPS.map((step) => document.getElementById(step.id)).filter((section): section is HTMLElement => section !== null)
    const observer = new IntersectionObserver(
      (entries) => {
        const hit = entries.find((entry) => entry.isIntersecting)
        if (hit) setActive(hit.target.id as StepId)
      },
      { rootMargin: '-45% 0px -54% 0px' },
    )
    sections.forEach((section) => observer.observe(section))
    return () => observer.disconnect()
  }, [])

  return active
}

/** A pine band that sticks under the top bar through the feature sections and marks the one in view. */
export function StepBar() {
  const active = useActiveStep()
  const listRef = useRef<HTMLOListElement>(null)

  // On phones the band scrolls sideways; keep the current step in view.
  useEffect(() => {
    const list = listRef.current
    const item = list?.querySelector<HTMLElement>('[aria-current="step"]')?.parentElement
    if (list && item && list.scrollWidth > list.clientWidth) list.scrollLeft = item.offsetLeft - 24
  }, [active])

  return (
    <nav aria-label="Steps" className="lp-tone-pine sticky top-16 z-40 border-y border-line">
      <ol ref={listRef} className="relative no-scrollbar mx-auto grid h-12 max-w-[1160px] grid-cols-[repeat(5,max-content)] items-center gap-8 overflow-x-auto px-6 sm:grid-cols-5 xl:px-10">
        {STEPS.map((step) => {
          const current = step.id === active
          return (
            <li key={step.id}>
              <a href={`#${step.id}`} aria-current={current ? 'step' : undefined} className="group inline-flex items-baseline gap-2 rounded-sm">
                <span className={cn('tabular font-mono text-xs transition-colors duration-200', current ? 'text-coral' : 'text-cream/60')}>{step.number}</span>
                <span className={cn('text-lg leading-6 tracking-[-0.01em] transition-colors duration-200', current ? 'text-snow' : 'text-cream/60 group-hover:text-cream')}>{step.label}</span>
              </a>
            </li>
          )
        })}
      </ol>
    </nav>
  )
}
