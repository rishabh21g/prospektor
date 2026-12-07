import type { Icon } from '@phosphor-icons/react'
import { Brain, Envelope, MagnifyingGlass } from '@phosphor-icons/react/dist/ssr'
import { ProviderIcon } from '@/components/brand/provider-icon'
import { BYOK, KEY_GROUPS } from './content'
import { Reveal } from './reveal'
import { Section, SectionHead } from './section'

const GROUP_ICONS: readonly Icon[] = [Envelope, MagnifyingGlass, Brain]

/** Every optional provider, grouped by what it adds, with the variable that turns it on. */
export function Keys() {
  return (
    <Section id={BYOK.id} tone="pine" labelledBy={`${BYOK.id}-title`}>
      <div className="lp-container">
        <Reveal>
          <SectionHead copy={BYOK} />
        </Reveal>
        <div className="mt-14 grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {KEY_GROUPS.map((group, index) => {
            const GroupIcon = GROUP_ICONS[index]!
            return (
              <Reveal key={group.title} delay={index * 0.05} className="h-full">
                <article className="lp-card h-full">
                  <div className="p-5">
                    <GroupIcon aria-hidden="true" weight="duotone" className="size-5 text-coral" />
                    <h3 className="mt-3 text-[1.375rem] leading-7 tracking-[-0.02em] text-ink">{group.title}</h3>
                    <p className="mt-1 text-[15px] text-ink-2">{group.caption}</p>
                  </div>
                  <ul className="space-y-1 border-t border-line p-5">
                    {group.items.map((item) => (
                      <li key={item.name} className="flex items-start gap-3 py-1.5">
                        <ProviderIcon id={item.icon} className="mt-0.5 size-4 text-ink-2" />
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-sm text-ink">{item.name}</span>
                          {item.env ? <code className="lp-code mt-1 max-w-full text-[11px] leading-4 text-ink-2">{item.env}</code> : null}
                        </span>
                      </li>
                    ))}
                  </ul>
                </article>
              </Reveal>
            )
          })}
        </div>
      </div>
    </Section>
  )
}
