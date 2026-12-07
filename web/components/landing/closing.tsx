import { CTA, SELF_HOST_HREF } from './content'
import { PillLink } from './pill-link'
import { Section } from './section'

/** The close: a headline over a still flame glow, and one button. */
export function Closing() {
  return (
    <Section tone="pine" labelledBy="closing-title" bare className="relative overflow-hidden px-6 py-28 md:py-36 xl:px-10">
      <div aria-hidden="true" className="lp-glow pointer-events-none absolute inset-0 -z-10" />
      <div className="lp-container">
        <h2 id="closing-title" className="lp-headline max-w-[40rem] text-[clamp(2.5rem,5.2vw,3.5rem)] text-snow">
          {CTA.lead} <span className="lp-accent text-cream">{CTA.accent}</span>
        </h2>
        <PillLink href={SELF_HOST_HREF} className="mt-10 h-12 rounded-lg px-5 text-base">
          Get started
        </PillLink>
      </div>
    </Section>
  )
}
