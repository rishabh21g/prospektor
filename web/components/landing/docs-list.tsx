import { ArrowRight } from '@phosphor-icons/react/dist/ssr'
import { DOC_LINKS, DOCS_COPY, DOCS_HREF } from './content'
import { Reveal } from './reveal'
import { Eyebrow, Headline, Section } from './section'

/** A few starting points in the docs, as a list of rows with a kind, a title and an arrow. */
export function DocsList() {
  return (
    <Section id={DOCS_COPY.id} tone="pine" labelledBy={`${DOCS_COPY.id}-title`}>
      <div className="lp-container grid gap-10 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] lg:gap-16">
        <Reveal>
          <Eyebrow className="mb-4">{DOCS_COPY.eyebrow}</Eyebrow>
          <Headline copy={DOCS_COPY} id={`${DOCS_COPY.id}-title`} />
          <a href={DOCS_HREF} className="group mt-8 inline-flex items-center gap-2 rounded-sm text-base text-ink">
            All docs
            <ArrowRight aria-hidden="true" className="size-4 text-coral transition-transform duration-200 group-hover:translate-x-0.5" />
          </a>
        </Reveal>
        <Reveal delay={0.06}>
          <ul className="border-t border-line">
            {DOC_LINKS.map((doc) => (
              <li key={doc.href} className="border-b border-line">
                <a href={doc.href} className="group grid grid-cols-[6rem_minmax(0,1fr)_auto] items-start gap-4 rounded-sm py-6 sm:grid-cols-[7.5rem_minmax(0,1fr)_auto]">
                  <span className="pt-1.5 font-mono text-xs uppercase tracking-[0.08em] text-ink-2">{doc.kind}</span>
                  <span className="text-[1.375rem] leading-7 tracking-[-0.02em] text-ink transition-colors duration-200 group-hover:text-snow">{doc.title}</span>
                  <ArrowRight aria-hidden="true" className="mt-1.5 size-4 text-coral transition-transform duration-200 group-hover:translate-x-0.5" />
                </a>
              </li>
            ))}
          </ul>
        </Reveal>
      </div>
    </Section>
  )
}
