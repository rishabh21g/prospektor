import { ArrowUpRight } from '@phosphor-icons/react/dist/ssr'
import { CodeTabs } from './code-tabs'
import { HERO, HOSTED_URL, SELF_HOST_HREF } from './content'
import { HeroMap } from './hero-map'
import { HeroRecords } from './hero-records'
import { PillLink } from './pill-link'
import { Reveal } from './reveal'
import { Eyebrow, Section } from './section'

/** What it is in one line, two ways in, and the commands to start. */
export function Hero() {
  return (
    <Section tone="pine" labelledBy="hero-title" bare className="lp-hero relative overflow-hidden px-6 pb-[72px] pt-[128px] xl:px-10 xl:pt-[152px]">
      <HeroRecords />
      <div aria-hidden="true" className="pointer-events-none absolute inset-y-0 right-0 -z-10 w-full opacity-50 [mask-image:linear-gradient(to_right,transparent,black_45%)] md:w-[62%] md:opacity-100">
        <HeroMap className="h-full w-full" />
      </div>

      <div className="lp-container relative">
        <div className="max-w-[44rem]">
          <Eyebrow>{HERO.eyebrow}</Eyebrow>
          <h1 id="hero-title" className="lp-hero-title mt-5 text-cream">
            {HERO.lead} <span className="lp-accent">{HERO.accent}</span>
          </h1>
          <p className="lp-body mt-6 max-w-[34rem] text-lg leading-7">{HERO.sub}</p>
          <div className="mt-8 flex flex-wrap items-center gap-3">
            <PillLink href={SELF_HOST_HREF}>Self-host</PillLink>
            {HOSTED_URL ? (
              <PillLink href={HOSTED_URL} variant="outline">
                Use hosted
                <ArrowUpRight aria-hidden="true" />
              </PillLink>
            ) : null}
          </div>
        </div>
        <Reveal delay={0.1} className="mt-12 max-w-[42rem]">
          <CodeTabs label="Ways to run Prospektor" />
        </Reveal>
      </div>
    </Section>
  )
}
