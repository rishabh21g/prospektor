import type { ReactNode } from 'react'
import { cn } from '@/lib/utils'
import type { SectionCopy } from './content'

export type Tone = 'pine' | 'sheet' | 'cream'

interface SectionProps {
  id?: string
  tone: Tone
  labelledBy?: string
  /** Leave out the standard padding, for bands that set their own. */
  bare?: boolean
  className?: string
  children: ReactNode
}

/** A full-width band in one fixed colour. The nav reads `data-nav-theme` to match it. */
export function Section({ id, tone, labelledBy, bare = false, className, children }: SectionProps) {
  return (
    <section
      id={id}
      aria-labelledby={labelledBy}
      data-nav-theme={tone === 'pine' ? 'dark' : 'light'}
      className={cn(`lp-tone-${tone}`, 'grain', !bare && 'lp-section', className)}
    >
      {children}
    </section>
  )
}

export function Eyebrow({ children, className }: { children: ReactNode; className?: string }) {
  return <p className={cn('lp-eyebrow', className)}>{children}</p>
}

/** A two-line headline whose last phrase is the accent, in Geist Pixel. */
export function Headline({ copy, id, className }: { copy: Pick<SectionCopy, 'lead' | 'accent'>; id?: string; className?: string }) {
  return (
    <h2 id={id} className={cn('lp-headline', className)}>
      {copy.lead} <span className="lp-accent">{copy.accent}</span>
    </h2>
  )
}

/** Eyebrow, headline and paragraph stacked: the text half of a feature section. */
export function SectionIntro({ copy, className }: { copy: SectionCopy; className?: string }) {
  return (
    <div className={className}>
      {copy.eyebrow ? <Eyebrow className="mb-4">{copy.eyebrow}</Eyebrow> : null}
      <Headline copy={copy} id={`${copy.id}-title`} className="max-w-[30rem]" />
      {copy.body ? <p className="lp-body mt-6 max-w-[28rem]">{copy.body}</p> : null}
    </div>
  )
}

/** Headline on the left, paragraph in a right-hand column: the head of a wide section. */
export function SectionHead({ copy, className, children }: { copy: SectionCopy; className?: string; children?: ReactNode }) {
  return (
    <div className={cn('grid gap-6 lg:grid-cols-[minmax(0,7fr)_minmax(0,5fr)] lg:gap-16', className)}>
      <div>
        {copy.eyebrow ? <Eyebrow className="mb-4">{copy.eyebrow}</Eyebrow> : null}
        <Headline copy={copy} id={`${copy.id}-title`} className="max-w-[36rem]" />
      </div>
      {copy.body || children ? (
        <div className="lg:pt-10">
          {copy.body ? <p className="lp-body">{copy.body}</p> : null}
          {children}
        </div>
      ) : null}
    </div>
  )
}
