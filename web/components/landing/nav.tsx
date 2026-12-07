'use client'

import Link from 'next/link'
import { Coffee, GithubLogo, List, Star } from '@phosphor-icons/react'
import { Wordmark } from '@/components/shell/wordmark'
import { SUPPORT_LINKS } from '@/components/support/support-links'
import { Button } from '@/components/wensity/button'
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from '@/components/wensity/sheet'
import { cn } from '@/lib/utils'
import { DOCS_HREF, REPO_URL, SELF_HOST_HREF, type Journey } from './content'
import { PillLink } from './pill-link'
import { useNavTheme } from './use-nav-theme'

const LINKS = [
  { label: 'How it works', href: '#how' },
  { label: 'FAQ', href: '#questions' },
  { label: 'Docs', href: DOCS_HREF },
  { label: 'Self-host', href: SELF_HOST_HREF },
] as const

const COFFEE_HREF = SUPPORT_LINKS[0]!.href

function TextLink({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) {
  return (
    <PillLink href={href} variant="ghost" size="sm" className={cn('px-3 font-normal text-[color-mix(in_oklab,var(--ink)_70%,transparent)] hover:text-ink', className)}>
      {children}
    </PillLink>
  )
}

/** Phones: the links in a sheet from the right. */
function MobileMenu() {
  return (
    <Sheet>
      <SheetTrigger asChild>
        <Button variant="ghost" size="icon" aria-label="Open menu" className="rounded-full text-ink lg:hidden">
          <List aria-hidden="true" />
        </Button>
      </SheetTrigger>
      <SheetContent side="right" className="lp-tone-pine w-[min(20rem,85vw)] p-6">
        <SheetTitle className="lp-eyebrow">Menu</SheetTitle>
        <ul className="mt-6 flex flex-col gap-1">
          {LINKS.map((link) => (
            <li key={link.label}>
              <TextLink href={link.href} className="h-10 w-full justify-start text-base">
                {link.label}
              </TextLink>
            </li>
          ))}
          <li>
            <PillLink href={REPO_URL} external variant="ghost" size="sm" className="h-10 w-full justify-start px-3 text-base font-normal">
              <GithubLogo aria-hidden="true" /> GitHub
            </PillLink>
          </li>
          <li>
            <PillLink href={COFFEE_HREF} external variant="ghost" size="sm" className="h-10 w-full justify-start px-3 text-base font-normal">
              <Coffee aria-hidden="true" /> Buy me a coffee
            </PillLink>
          </li>
        </ul>
      </SheetContent>
    </Sheet>
  )
}

/** The fixed top bar: pine-deep over dark sections, sheet over light ones. */
export function Nav({ journey }: { journey: Journey }) {
  const theme = useNavTheme(32)
  return (
    <header className={cn('lp-bar fixed inset-x-0 top-0 z-50', theme === 'dark' ? 'lp-tone-pine lp-nav-dark' : 'lp-tone-sheet')}>
      <div className="mx-auto flex h-16 max-w-[1160px] items-center justify-between gap-4 px-6 xl:px-10">
        <Link href="/" aria-label="Prospektor, home" className="rounded-sm">
          <Wordmark className="text-[1.375rem]" />
        </Link>
        <nav aria-label="Main" className="absolute left-1/2 hidden -translate-x-1/2 lg:block">
          <ul className="flex items-center">
            {LINKS.map((link) => (
              <li key={link.label}>
                <TextLink href={link.href}>{link.label}</TextLink>
              </li>
            ))}
          </ul>
        </nav>
        <div className="flex items-center gap-1">
          <PillLink href={COFFEE_HREF} external variant="ghost" size="sm" className="hidden w-8 px-0 text-ink-2 hover:text-ink sm:inline-flex" aria-label="Buy me a coffee">
            <Coffee aria-hidden="true" />
          </PillLink>
          <PillLink href={REPO_URL} external variant="ghost" size="sm" className="hidden px-2.5 font-normal text-ink-2 hover:text-ink sm:inline-flex" aria-label="Star Prospektor on GitHub">
            <GithubLogo aria-hidden="true" />
            <Star aria-hidden="true" weight="fill" className="size-3!" />
            <span className="text-sm">Star</span>
          </PillLink>
          <PillLink href={journey.signIn.href} size="sm" className="ml-2">
            {journey.signIn.label}
          </PillLink>
          <MobileMenu />
        </div>
      </div>
    </header>
  )
}
