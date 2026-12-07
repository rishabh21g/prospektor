import { IconCoffee, IconHeart, type Icon } from '@tabler/icons-react'
import { cn } from '@/lib/utils'

interface SupportLink {
  label: string
  href: string
  icon: Icon
}

export const SUPPORT_LINKS: readonly SupportLink[] = [
  { label: 'Buy me a coffee', href: 'https://buymeachai.ezee.li/rishabh21g', icon: IconCoffee },
  { label: 'Sponsor', href: 'https://github.com/sponsors/rishabh21g', icon: IconHeart },
]

const chip =
  'inline-flex h-7 items-center gap-1.5 rounded-full border border-line bg-paper-raised px-2.5 text-xs font-medium text-ink-2 transition-colors duration-(--dur-quick) hover:border-line-strong hover:text-ink'

/** Two pill links for supporting the project; `only` picks one of them. */
export function SupportChips({ className, only }: { className?: string; only?: 'coffee' | 'sponsor' }) {
  const links = only ? SUPPORT_LINKS.filter((_, index) => (only === 'coffee' ? index === 0 : index === 1)) : SUPPORT_LINKS
  return (
    <div className={cn('flex flex-wrap items-center gap-2', className)}>
      {links.map((link) => (
        <a key={link.href} href={link.href} target="_blank" rel="noopener noreferrer" className={chip}>
          <link.icon aria-hidden="true" className="size-3.5" stroke={1.75} />
          {link.label}
        </a>
      ))}
    </div>
  )
}
