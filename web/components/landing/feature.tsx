import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import type { SectionCopy } from './content'
import { Reveal } from './reveal'
import { Section, SectionIntro, type Tone } from './section'

interface FeatureProps {
  copy: SectionCopy
  tone: Tone
  /** Put the text on the right from 1024px. */
  flip?: boolean
  /** Under the paragraph: a list, a legend, a button. */
  extra?: ReactNode
  children: ReactNode
}

/** Text on one side, a product mock on the other. */
export function Feature({ copy, tone, flip = false, extra, children }: FeatureProps) {
  return (
    <Section id={copy.id} tone={tone} labelledBy={`${copy.id}-title`}>
      <div className={cn('lp-container grid items-center gap-12 lg:gap-16', flip ? 'lg:grid-cols-[minmax(0,7fr)_minmax(0,5fr)]' : 'lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]')}>
        <Reveal className={cn(flip && 'lg:order-2')}>
          <SectionIntro copy={copy} />
          {extra}
        </Reveal>
        <Reveal delay={0.06} className={cn('min-w-0', flip && 'lg:order-1')}>
          {children}
        </Reveal>
      </div>
    </Section>
  )
}
