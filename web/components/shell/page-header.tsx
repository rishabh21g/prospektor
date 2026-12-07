'use client'

import Link from 'next/link'
import { ArrowLeft, List } from '@phosphor-icons/react'
import { Button } from '@/components/wensity/button'
import { cn } from '@/lib/utils'
import { useShell } from './app-shell'
import { Banner } from './banner'

interface PageHeaderProps {
  title: string
  /** One word of the title set in the accent face. Sparingly: Home's title, not every page. */
  accent?: string
  /** A small mono label above the title: where this page sits. */
  eyebrow?: React.ReactNode
  /** One line of context under the title. */
  context?: React.ReactNode
  /** The page's single solid button. */
  action?: React.ReactNode
  /** Third-level pages only: one "back to" link, in the eyebrow's place. */
  back?: { href: string; label: string }
  /** Keep the header in view while the page scrolls (from 768px). */
  sticky?: boolean
}

/* Heights are fixed per row (eyebrow 16+8, title 36, context 4+22, padding 20+16) so a page
   with sticky content below can offset it: back + title + context is 122px plus the 1px line. */

function Title({ title, accent }: { title: string; accent?: string }) {
  const at = accent ? title.lastIndexOf(accent) : -1
  if (!accent || at < 0) return title
  return (
    <>
      {title.slice(0, at)}
      <span className="accent-word">{accent}</span>
      {title.slice(at + accent.length)}
    </>
  )
}

/** Eyebrow or back link, the display title, optional context, the one primary action, then the banner slot. */
export function PageHeader({ title, accent, eyebrow, context, action, back, sticky = false }: PageHeaderProps) {
  const { openDrawer } = useShell()
  return (
    <>
      <header className={cn('border-b border-line bg-paper px-4 sm:px-6', sticky && 'md:sticky md:top-0 md:z-20')}>
        <div className="flex items-end gap-3 pb-4 pt-5">
          <Button variant="ghost" size="icon" onClick={openDrawer} aria-label="Open navigation" className="-ml-2 hidden self-center rounded-full sm:inline-flex lg:hidden">
            <List aria-hidden="true" className="size-5" />
          </Button>
          <div className="min-w-0 flex-1">
            {back ? (
              <Link
                href={back.href}
                className="eyebrow mb-2 flex h-4 w-fit items-center gap-1.5 text-ink-2 transition-colors duration-[var(--dur-move)] hover:text-ink"
              >
                <ArrowLeft aria-hidden="true" className="size-3" weight="bold" />
                {back.label}
              </Link>
            ) : eyebrow ? (
              <p className="eyebrow mb-2 h-4 truncate text-ink-2">{eyebrow}</p>
            ) : null}
            <h1 className="truncate font-display text-[1.75rem] font-medium leading-9 tracking-[-0.03em] text-ink sm:text-[2rem]"><Title title={title} accent={accent} /></h1>
            {context ? <p className="mt-1 truncate text-ink-2 max-sm:hidden">{context}</p> : null}
          </div>
          {action ? <div className="shrink-0">{action}</div> : null}
        </div>
      </header>
      <div className="px-4 pt-4 empty:hidden sm:px-6">
        <Banner />
      </div>
    </>
  )
}

/** The content region under a header: page gutters, and 720px for forms and settings. */
export function PageBody({ narrow = false, wide = false, children }: { narrow?: boolean; wide?: boolean; children: React.ReactNode }) {
  return <div className={cn('px-4 py-8 sm:px-6', narrow && 'max-w-[720px]', wide && 'max-w-[1120px]')}>{children}</div>
}
