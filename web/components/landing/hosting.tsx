import { ArrowUpRight, Check, Cloud, HardDrives } from '@phosphor-icons/react/dist/ssr'
import type { ReactNode } from 'react'
import { HOSTED_POINTS, HOSTED_URL, HOSTING, SELF_HOST_HREF, SELF_HOSTED_POINTS, type Journey } from './content'
import { PillLink } from './pill-link'
import { Reveal } from './reveal'
import { Eyebrow, Headline, Section } from './section'

function Option({ icon, title, points, action, note }: { icon: ReactNode; title: string; points: string[]; action: ReactNode; note?: string | null }) {
  return (
    <div className="lp-card flex h-full flex-col p-6 sm:p-8">
      <div className="flex items-center gap-3">
        <span className="flex size-10 items-center justify-center rounded-[10px] bg-pine text-coral">{icon}</span>
        <h3 className="font-display text-[1.875rem] leading-9 tracking-[-0.03em] text-ink">{title}</h3>
      </div>
      <ul className="mt-6 flex-1 space-y-3">
        {points.map((point) => (
          <li key={point} className="flex items-start gap-3 text-ink-2">
            <Check aria-hidden="true" className="mt-1 size-4 shrink-0 text-coral" />
            {point}
          </li>
        ))}
      </ul>
      <div className="mt-8">{action}</div>
      {note ? <p className="mt-3 text-sm text-ink-2">{note}</p> : null}
    </div>
  )
}

/** The two ways to run it. The hosted card links out only when the build names a hosted instance. */
export function Hosting({ journey }: { journey: Journey }) {
  const hostedHref = HOSTED_URL ?? journey.signIn.href
  return (
    <Section id={HOSTING.id} tone="pine" labelledBy={`${HOSTING.id}-title`}>
      <div className="lp-container">
        <Reveal>
          <Eyebrow>{HOSTING.eyebrow}</Eyebrow>
          <Headline copy={HOSTING} id={`${HOSTING.id}-title`} className="mt-4" />
          <p className="lp-body mt-5">{HOSTING.body}</p>
        </Reveal>
        <div className="mt-12 grid gap-4 md:grid-cols-2">
          <Reveal className="h-full">
            <Option
              icon={<Cloud aria-hidden="true" weight="duotone" className="size-5" />}
              title="Hosted"
              points={HOSTED_POINTS}
              note={journey.note}
              action={
                <PillLink href={hostedHref}>
                  {HOSTED_URL ? 'Use hosted' : journey.signIn.label}
                  {HOSTED_URL ? <ArrowUpRight aria-hidden="true" /> : null}
                </PillLink>
              }
            />
          </Reveal>
          <Reveal delay={0.06} className="h-full">
            <Option
              icon={<HardDrives aria-hidden="true" weight="duotone" className="size-5" />}
              title="Self-hosted"
              points={SELF_HOSTED_POINTS}
              action={
                <PillLink href={SELF_HOST_HREF} variant="outline">
                  Self-hosting guide
                </PillLink>
              }
            />
          </Reveal>
        </div>
      </div>
    </Section>
  )
}
