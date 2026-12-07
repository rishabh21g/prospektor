'use client'

/* How it works, drawn from 1024px. The sources converge on Discover and a flame line runs through
   the steps (Magic UI's animated beams, swept once); a bump over the last link marks the optional
   verify step; a loop returns underneath. Everything sits in a 1120×470 box: lines are SVG in it,
   labels are HTML placed by percentage so their text never scales. */

import { createRef, useMemo, type RefObject } from 'react'
import { ListChecks, SealCheck } from '@phosphor-icons/react'
import { useReducedMotion } from 'motion/react'
import { ProviderIcon } from '@/components/brand/provider-icon'
import { AnimatedBeam } from '@/components/ui/animated-beam'
import { cn } from '@/lib/utils'
import { FLOW, FLOW_SOURCES, FLOW_STEPS } from './content'
import { STEP_ICONS } from './step-icons'
import { useInViewFlag } from './use-in-view-flag'

const W = 1120
const H = 470
const MID = 180
const NODE = 64
const NODE_X = [340, 540, 740, 1000]
const SOURCE_Y = [84, 124, 164, 204, 244, 284]
const SOURCE_END = 172
const BUMP_Y = 112
const LOOP_Y = 430
const LOOP_LEFT = 24
const LOOP_RIGHT = 1096
// Beams take colour strings, not classes: the brand tokens' values.
const PINE = '#001c16'
const FLAME = '#ed5126'
const CORAL = '#ff8a66'

const x = (value: number) => `${(value / W) * 100}%`
const y = (value: number) => `${(value / H) * 100}%`

function useRefs(count: number): RefObject<HTMLSpanElement | null>[] {
  return useMemo(() => Array.from({ length: count }, () => createRef<HTMLSpanElement>()), [count])
}

function Anchor({ anchorRef, side }: { anchorRef: RefObject<HTMLSpanElement | null>; side: 'left' | 'right' }) {
  return <span ref={anchorRef} aria-hidden="true" className={cn('absolute top-1/2 size-0', side === 'left' ? 'left-0' : 'right-0')} />
}

/** The verify bump and the loop home: drawn once, in view. */
function Lines() {
  const [, , enrich, deliver] = NODE_X as [number, number, number, number]
  const from = enrich + NODE / 2
  const to = deliver - NODE / 2
  return (
    <svg aria-hidden="true" viewBox={`0 0 ${W} ${H}`} className="absolute inset-0 h-full w-full" fill="none">
      <path pathLength={1} className="lp-draw stroke-flame" strokeWidth="1.5" d={`M${from} ${MID}C${from + 40} ${MID} ${from + 34} ${BUMP_Y} ${from + 74} ${BUMP_Y}H${to - 74}C${to - 34} ${BUMP_Y} ${to - 40} ${MID} ${to} ${MID}`} />
      <path
        pathLength={1}
        className="lp-draw stroke-pine/35"
        strokeWidth="1.25"
        d={`M${deliver + NODE / 2} ${MID}H${LOOP_RIGHT - 24}Q${LOOP_RIGHT} ${MID} ${LOOP_RIGHT} ${MID + 24}V${LOOP_Y - 24}Q${LOOP_RIGHT} ${LOOP_Y} ${LOOP_RIGHT - 24} ${LOOP_Y}H${LOOP_LEFT + 24}Q${LOOP_LEFT} ${LOOP_Y} ${LOOP_LEFT} ${LOOP_Y - 24}V${SOURCE_Y[5]! + 26}`}
      />
      <path className="stroke-pine/45" strokeWidth="1.25" d={`M${LOOP_LEFT - 6} ${SOURCE_Y[5]! + 34}l6 -7 6 7M${LOOP_RIGHT - 6} ${MID + 120}l6 7 6 -7M${W / 2 - 116} ${LOOP_Y - 6}l-7 6 7 6`} />
    </svg>
  )
}

export function FlowDiagram({ className }: { className?: string }) {
  const [containerRef, drawn] = useInViewFlag<HTMLDivElement>({ once: true, rootMargin: '0px 0px -15% 0px' })
  const reduced = useReducedMotion() ?? false
  const sourceEnds = useRefs(FLOW_SOURCES.length)
  const nodeIns = useRefs(FLOW_STEPS.length)
  const nodeOuts = useRefs(FLOW_STEPS.length)
  const sweep = (from: string, to: string) => (reduced ? { gradientStartColor: 'transparent', gradientStopColor: 'transparent' } : { gradientStartColor: from, gradientStopColor: to })

  return (
    <div ref={containerRef} data-drawn={drawn} className={cn('relative w-full', className)} style={{ aspectRatio: `${W} / ${H}` }}>
      <Lines />
      {drawn ? (
        <>
          {sourceEnds.map((end, index) => (
            <AnimatedBeam key={`source-${index}`} containerRef={containerRef} fromRef={end} toRef={nodeIns[0]!} pathColor={PINE} pathOpacity={0.3} pathWidth={1} duration={1.4} delay={index * 0.06} repeat={0} {...sweep(CORAL, FLAME)} />
          ))}
          {[0, 1, 2].map((index) => (
            <AnimatedBeam key={`step-${index}`} containerRef={containerRef} fromRef={nodeOuts[index]!} toRef={nodeIns[index + 1]!} pathColor={FLAME} pathOpacity={1} pathWidth={1.5} duration={1.2} delay={0.4 + index * 0.15} repeat={0} {...sweep(CORAL, '#ffffff')} />
          ))}
        </>
      ) : null}

      <p className="absolute left-0 -translate-y-1/2 text-sm font-medium text-ink" style={{ top: y(44) }}>
        {FLOW.sourcesLabel}
      </p>
      <ul aria-label="Sources">
        {FLOW_SOURCES.map((source, index) => (
          <li key={source.name} className="absolute left-0 flex -translate-y-1/2 items-center gap-2.5 text-[15px] text-ink" style={{ top: y(SOURCE_Y[index]!), width: x(SOURCE_END) }}>
            <ProviderIcon id={source.icon} className="size-4 text-ink-2" />
            <span className="truncate">{source.name}</span>
            <Anchor anchorRef={sourceEnds[index]!} side="right" />
          </li>
        ))}
      </ul>

      <ol aria-label="Steps">
        {FLOW_STEPS.map((step, index) => {
          const StepIcon = STEP_ICONS[index]!
          return (
            <li key={step.number}>
              <span
                aria-hidden="true"
                className={cn('absolute z-10 flex -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-[12px]', index === 0 ? 'bg-flame text-snow' : 'bg-pine text-cream')}
                style={{ left: x(NODE_X[index]!), top: y(MID), width: NODE, height: NODE }}
              >
                <StepIcon weight="duotone" className="size-7" />
                <Anchor anchorRef={nodeIns[index]!} side="left" />
                <Anchor anchorRef={nodeOuts[index]!} side="right" />
              </span>
              <div className="absolute w-44 -translate-x-1/2 text-center" style={{ left: x(NODE_X[index]!), top: y(MID + NODE / 2 + 22) }}>
                <p className="font-mono text-xs text-flame-text">{step.number}</p>
                <p className="mt-2 font-display text-[1.875rem] leading-8 tracking-[-0.03em] text-ink">{step.title}</p>
                <p className="mt-2 text-base leading-6 text-ink-2">{step.caption}</p>
              </div>
            </li>
          )
        })}
      </ol>

      <div className="absolute flex -translate-x-1/2 -translate-y-1/2 flex-col items-center" style={{ left: x((NODE_X[2]! + NODE_X[3]!) / 2), top: y(BUMP_Y) }}>
        <p className="absolute bottom-full mb-2 whitespace-nowrap text-sm text-ink">{FLOW.bump}</p>
        <span className="flex size-9 items-center justify-center rounded-full border border-pine bg-sheet text-pine">
          <SealCheck aria-hidden="true" weight="duotone" className="size-5" />
        </span>
      </div>
      <p className="absolute -translate-x-1/2 whitespace-nowrap text-sm text-ink-2" style={{ left: x((NODE_X[2]! + NODE_X[3]!) / 2), top: y(MID + 12) }}>
        {FLOW.bumpAlt}
      </p>

      <div className="absolute flex -translate-y-1/2 items-center gap-4 bg-sheet py-1 pl-4" style={{ right: x(W - NODE_X[3]! - 22), top: y(LOOP_Y) }}>
        <div className="text-right">
          <p className="font-display text-xl leading-6 tracking-[-0.02em] text-ink">{FLOW.endTitle}</p>
          <p className="font-mono text-xs text-ink-2">{FLOW.endNote}</p>
        </div>
        <span aria-hidden="true" className="flex size-11 items-center justify-center rounded-[10px] border-2 border-pine bg-sheet text-pine">
          <ListChecks weight="duotone" className="size-5" />
        </span>
      </div>
      <p className="absolute -translate-x-1/2 whitespace-nowrap text-base text-ink-2" style={{ left: x(W / 2 - 120), top: y(LOOP_Y + 14) }}>
        {FLOW.loop}
      </p>
    </div>
  )
}
