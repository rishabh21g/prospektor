/* The enrichment waterfall as a drawing: a lead falls through the finders, cheapest first, and
   leaves at the first one with a verified answer. The rail and the exit lane are SVG; each row's
   height follows its text, so every row draws its own piece of line. */

import { ArrowDown, Envelope, SealCheck } from '@phosphor-icons/react/dist/ssr'
import { ProviderIcon } from '@/components/brand/provider-icon'
import { Badge } from '@/components/wensity/badge'
import { cn } from '@/lib/utils'
import { VERIFIERS, WATERFALL, WATERFALL_LEAD, type WaterfallState } from './content'

type Stroke = 'live' | 'dim' | 'none'

/** A vertical line through the middle of its cell, as tall as the row. */
function VLine({ from, to, stroke }: { from: number; to: number; stroke: Stroke }) {
  if (stroke === 'none') return null
  return (
    <svg aria-hidden="true" viewBox="0 0 2 100" preserveAspectRatio="none" className="absolute inset-y-0 left-1/2 h-full w-0.5 -translate-x-1/2 overflow-visible">
      <line
        x1="1"
        x2="1"
        y1={from}
        y2={to}
        vectorEffect="non-scaling-stroke"
        strokeWidth="1.5"
        strokeDasharray={stroke === 'dim' ? '3 4' : undefined}
        className={stroke === 'live' ? 'stroke-coral' : 'stroke-cream/25'}
      />
    </svg>
  )
}

/** The left rail: line in, a node, line out. */
function Rail({ above, below, node }: { above: Stroke; below: Stroke; node: 'start' | WaterfallState }) {
  return (
    <div aria-hidden="true" className="relative w-8 shrink-0 self-stretch">
      <VLine from={0} to={50} stroke={above} />
      <VLine from={50} to={100} stroke={below} />
      <span
        className={cn(
          'absolute left-1/2 top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full',
          node === 'hit' || node === 'start' ? 'bg-coral' : node === 'skipped' ? 'border border-cream/30 bg-pine-raised' : 'bg-cream/50',
        )}
      />
    </div>
  )
}

/** The exit lane on the right: empty, the turn out of the hit row, or a straight run down. */
function Lane({ kind }: { kind: 'none' | 'turn' | 'run' }) {
  return (
    <div aria-hidden="true" className="relative w-6 shrink-0 self-stretch">
      {kind === 'run' ? <VLine from={0} to={100} stroke="live" /> : null}
      {kind === 'turn' ? (
        <>
          <svg viewBox="0 0 24 12" className="absolute left-0 top-1/2 h-3 w-6 -translate-y-px overflow-visible">
            <path d="M-4 0H6a6 6 0 0 1 6 6v6" fill="none" strokeWidth="1.5" className="stroke-coral" />
          </svg>
          <svg viewBox="0 0 2 100" preserveAspectRatio="none" className="absolute bottom-0 left-1/2 h-[calc(50%-11px)] w-0.5 -translate-x-1/2 overflow-visible">
            <line x1="1" x2="1" y1="0" y2="100" vectorEffect="non-scaling-stroke" strokeWidth="1.5" className="stroke-coral" />
          </svg>
        </>
      ) : null}
    </div>
  )
}

const STATE_LABEL: Record<WaterfallState, string> = { miss: 'no email', hit: 'found · verified', skipped: 'skipped' }

function StepRow({ index }: { index: number }) {
  const step = WATERFALL[index]!
  const hitAt = WATERFALL.findIndex((candidate) => candidate.state === 'hit')
  const live = index <= hitAt
  const last = index === WATERFALL.length - 1
  return (
    <li className="flex items-stretch">
      <Rail above={live ? 'live' : 'dim'} below={last ? 'none' : index < hitAt ? 'live' : 'dim'} node={step.state} />
      <div
        className={cn(
          'my-1 flex min-w-0 flex-1 items-center gap-3 rounded-[10px] border px-3 py-2.5',
          step.state === 'hit' ? 'lp-row-active border-transparent' : 'border-cream/10',
          step.state === 'skipped' && 'opacity-45',
        )}
      >
        <span className="tabular w-5 shrink-0 font-mono text-[11px] text-ink-3">{String(index + 1).padStart(2, '0')}</span>
        <span className="flex size-8 shrink-0 items-center justify-center rounded-lg border border-cream/10 bg-pine text-cream">
          <ProviderIcon id={step.icon} className="size-4" />
        </span>
        <span className="min-w-0 flex-1 truncate text-sm text-ink">{step.name}</span>
        <span className="font-mono text-[11px] text-ink-3 max-sm:hidden">{step.cost}</span>
        <span className={cn('w-[7.5rem] shrink-0 text-right font-mono text-[11px] max-sm:w-auto', step.state === 'hit' ? 'text-coral' : 'text-ink-3')}>{STATE_LABEL[step.state]}</span>
      </div>
      <Lane kind={index === hitAt ? 'turn' : index > hitAt ? 'run' : 'none'} />
    </li>
  )
}

/** Where the lane comes back in: the verifiers, then the address with where it came from. */
function Exit() {
  const hit = WATERFALL.find((step) => step.state === 'hit')
  return (
    <div className="relative mr-3">
      <div className="ml-8 rounded-[10px] border border-cream/10 p-3">
        <p className="eyebrow text-ink-3">Verify</p>
        <ul className="mt-2 flex flex-wrap gap-2">
          {VERIFIERS.map((verifier, index) => (
            <li key={verifier.name}>
              <Badge
                variant="outline"
                radius="md"
                leftIcon={<ProviderIcon id={verifier.icon} />}
                rightIcon={index === 0 ? <span className="font-mono text-coral">ok</span> : undefined}
                className={cn('font-normal', index === 0 ? 'border-coral text-ink' : 'border-cream/10 text-ink-3')}
              >
                {verifier.name}
              </Badge>
            </li>
          ))}
        </ul>
      </div>
      <div aria-hidden="true" className="ml-8 flex h-6 items-center pl-4 text-coral">
        <ArrowDown className="size-4" />
      </div>
      <div className="ml-8 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-[10px] bg-coral/[0.1] px-4 py-3">
        <Envelope aria-hidden="true" className="size-5 shrink-0 text-coral" />
        <span className="min-w-0 flex-1 truncate font-mono text-sm text-ink">info@{WATERFALL_LEAD.domain}</span>
        <span className="inline-flex items-center gap-1 font-mono text-[11px] text-coral">
          <SealCheck aria-hidden="true" weight="fill" className="size-3.5" />
          via {hit?.name}
        </span>
      </div>
    </div>
  )
}

export function Waterfall() {
  return (
    <figure aria-label={`Example: an invented business, ${WATERFALL_LEAD.name}, falls through the finders until Hunter finds a verified email; the later finders are skipped.`} className="lp-card p-4 sm:p-5">
      <div className="flex items-stretch">
        <Rail above="none" below="live" node="start" />
        <div className="my-1 min-w-0 flex-1 py-1">
          <p className="eyebrow text-coral">Lead in</p>
          <p className="mt-1 truncate text-sm text-ink">
            {WATERFALL_LEAD.name} <span className="font-mono text-xs text-ink-3">{WATERFALL_LEAD.domain}</span>
          </p>
        </div>
        <Lane kind="none" />
      </div>
      <ol aria-label="Finders, cheapest first">
        {WATERFALL.map((step, index) => (
          <StepRow key={step.name} index={index} />
        ))}
      </ol>
      <Exit />
    </figure>
  )
}
