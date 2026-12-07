'use client'

import { LinkButton } from '@/components/shell/link-button'

/** Home sends an organisation with no searches to the first-run page; this remembers "not now". */
export const WELCOME_COOKIE = 'pk_welcome'

export function SkipWelcome() {
  return (
    <LinkButton
      href="/app"
      variant="outline"
      onClick={() => {
        document.cookie = `${WELCOME_COOKIE}=skipped; path=/; max-age=31536000; samesite=lax`
      }}
      className="border-line-strong bg-transparent text-ink-2 hover:border-ink hover:bg-transparent hover:text-ink max-sm:min-h-11"
    >
      Skip for now
    </LinkButton>
  )
}
