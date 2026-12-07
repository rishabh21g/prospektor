'use client'

import { Check } from '@phosphor-icons/react'
import { Stepper, StepperItem, StepperNav, StepperTrigger } from '@/components/reui/stepper'
import { cn } from '@/lib/utils'

export type FlowStepKey = 'site' | 'what' | 'where' | 'review'

export interface FlowStep {
  key: FlowStepKey
  label: string
}

/** The questions of a new search, in order. The first, your website, is optional. */
export const FLOW_STEPS: readonly FlowStep[] = [
  { key: 'site', label: 'Website' },
  { key: 'what', label: 'What' },
  { key: 'where', label: 'Where' },
  { key: 'review', label: 'Review' },
]

const SHOWN = FLOW_STEPS
const number = (index: number) => String(index + 1).padStart(2, '0')

interface Props {
  /** The step the form is on: the first one not yet answered. */
  current: FlowStepKey
  done: Partial<Record<FlowStepKey, boolean>>
  /** Moves to a step's question; the form is one page, so this scrolls and focuses. */
  onGo: (key: FlowStepKey) => void
  className?: string
}

/** The new-search questions as mono numbers and labels, the current number in the accent. A guide, not a gate: every question stays on the page. */
export function SearchSteps({ current, done, onGo, className }: Props) {
  const active = Math.max(1, SHOWN.findIndex((step) => step.key === current) + 1)
  return (
    <Stepper
      value={active}
      onValueChange={(value) => onGo(SHOWN[value - 1].key)}
      // A progress guide over one form, not tabs over panels: drop the tablist semantics.
      role="group"
      aria-orientation={undefined}
      aria-label="Steps of a new search"
      className={className}
    >
      <StepperNav className="gap-4 sm:gap-8">
        {SHOWN.map((step, index) => {
          const isCurrent = step.key === current
          const finished = Boolean(done[step.key]) && !isCurrent
          return (
            <StepperItem key={step.key} step={index + 1} completed={finished} className="not-last:flex-none">
              <StepperTrigger
                role={undefined}
                aria-selected={undefined}
                aria-controls={undefined}
                aria-current={isCurrent ? 'step' : undefined}
                tabIndex={0}
                className={cn(
                  'relative h-12 gap-1.5 rounded-none transition-colors duration-[var(--dur-move)] focus-visible:outline-solid focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-flag focus-visible:ring-0',
                  isCurrent ? 'text-ink' : finished ? 'text-ink-2 hover:text-ink' : 'text-ink-3 hover:text-ink-2',
                )}
              >
                <span className={cn('font-mono text-xs tabular', isCurrent ? 'text-flag-text' : 'text-ink-3')}>{number(index)}</span>
                <span className="text-base leading-none">{step.label}</span>
                {finished ? <Check aria-hidden="true" className="size-3.5 text-verified" weight="bold" /> : null}
                <span className="sr-only">{finished ? ', answered' : isCurrent ? ', current' : ''}</span>
              </StepperTrigger>
            </StepperItem>
          )
        })}
      </StepperNav>
    </Stepper>
  )
}
