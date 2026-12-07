import { ProviderIcon } from '@/components/brand/provider-icon'
import { Marquee } from '@/components/ui/marquee'
import { OPEN_SOURCES } from './content'
import { Section } from './section'

function SourceName({ source }: { source: (typeof OPEN_SOURCES)[number] }) {
  return (
    <span className="inline-flex items-center gap-2 whitespace-nowrap font-mono text-xs uppercase tracking-[0.08em] text-ink-2">
      <ProviderIcon id={source.icon} className="size-4 text-ink-3" />
      {source.name}
    </span>
  )
}

/** The datasets a list is built on, as a slow band. The list is also written out for screen readers. */
export function SourceTicker() {
  return (
    <Section tone="pine" bare labelledBy="sources-title" className="border-y border-cream/10 px-6 py-5 xl:px-10">
      <div className="lp-container flex flex-col gap-3 md:flex-row md:items-center md:gap-8">
        <h2 id="sources-title" className="eyebrow shrink-0 text-coral">
          Built on open data
        </h2>
        <ul className="sr-only">
          {OPEN_SOURCES.map((source) => (
            <li key={source.name}>{source.name}</li>
          ))}
        </ul>
        <div aria-hidden="true" className="min-w-0 flex-1 [mask-image:linear-gradient(to_right,transparent,black_8%,black_92%,transparent)]">
          <Marquee pauseOnHover repeat={3} className="p-0 [--duration:50s] [--gap:2.5rem]">
            {OPEN_SOURCES.map((source) => (
              <SourceName key={source.name} source={source} />
            ))}
          </Marquee>
        </div>
      </div>
    </Section>
  )
}
