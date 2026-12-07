import { ProviderIcon } from '@/components/brand/provider-icon'
import { Badge } from '@/components/wensity/badge'
import { cn } from '@/lib/utils'
import { FLOW, FLOW_SOURCES, FLOW_STEPS, HOW } from './content'
import { FlowDiagram } from './flow-diagram'
import { Reveal } from './reveal'
import { Section, SectionHead } from './section'
import { STEP_ICONS } from './step-icons'

/** Below 1024px the drawing becomes a list: the sources as badges, then the steps down a flame line. */
function FlowList() {
  return (
    <div className="lg:hidden">
      <p className="text-sm font-medium text-ink">{FLOW.sourcesLabel}</p>
      <ul aria-label="Sources" className="mt-3 flex flex-wrap gap-2">
        {FLOW_SOURCES.map((source) => (
          <li key={source.name}>
            <Badge variant="outline" size="lg" leftIcon={<ProviderIcon id={source.icon} className="text-ink-2" />} className="bg-sheet-raised font-normal">
              {source.name}
            </Badge>
          </li>
        ))}
      </ul>
      <ol aria-label="Steps" className="mt-10">
        {FLOW_STEPS.map((step, index) => {
          const StepIcon = STEP_ICONS[index]!
          return (
            <li key={step.number} className="relative flex gap-5 pb-10 last:pb-0">
              {index < FLOW_STEPS.length - 1 ? <span aria-hidden="true" className="absolute bottom-0 left-8 top-16 w-px bg-flame" /> : null}
              <span aria-hidden="true" className={cn('flex size-16 shrink-0 items-center justify-center rounded-[12px]', index === 0 ? 'bg-flame text-snow' : 'bg-pine text-cream')}>
                <StepIcon weight="duotone" className="size-7" />
              </span>
              <div>
                <p className="font-mono text-xs text-flame-text">{step.number}</p>
                <p className="mt-1 font-display text-[1.875rem] leading-8 tracking-[-0.03em] text-ink">{step.title}</p>
                <p className="mt-1 text-base text-ink-2">{step.caption}</p>
              </div>
            </li>
          )
        })}
      </ol>
      <p className="mt-10 border-t border-line pt-4 text-base text-ink-2">{FLOW.loop}.</p>
    </div>
  )
}

export function How() {
  return (
    <Section id={HOW.id} tone="sheet" labelledBy={`${HOW.id}-title`}>
      <div className="lp-container">
        <Reveal>
          <SectionHead copy={HOW} />
        </Reveal>
        <div className="mt-16 lg:mt-20">
          <FlowDiagram className="max-lg:hidden" />
          <FlowList />
        </div>
      </div>
    </Section>
  )
}
