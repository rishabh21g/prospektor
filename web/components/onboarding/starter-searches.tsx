'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { NEW_SEARCH_HREF } from '@/components/shell/nav'
import { Button } from '@/components/wensity/button'
import { useResolveStarter, type ResolvedStarter } from '@/lib/client/queries/onboarding'
import { draftToQuery, STARTER_SEARCHES, starterDraft } from '@/lib/search-draft'

interface Props {
  /** Fills the form in place. Without it, the new-search page is opened with the form filled. */
  onPick?: (start: ResolvedStarter) => void
  className?: string
}

/** Searches that fill the form in one click. They start nothing: the cost is still shown first. */
export function StarterSearches({ onPick, className }: Props) {
  const router = useRouter()
  const resolve = useResolveStarter()
  const [working, setWorking] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)

  async function pick(id: string) {
    const starter = STARTER_SEARCHES.find((entry) => entry.id === id)
    if (!starter || working) return
    setWorking(id)
    setFailed(false)
    try {
      const start = await resolve(starter)
      if (onPick) onPick(start)
      else router.push(`${NEW_SEARCH_HREF}?${draftToQuery(starterDraft(start.categoryId, start.place))}`)
    } catch {
      setFailed(true)
      setWorking(null)
      return
    }
    // When the page is changing, the button keeps working until the next one is on screen.
    if (onPick) setWorking(null)
  }

  return (
    <div className={className}>
      <p className="eyebrow text-ink-2">Or start from an example</p>
      <p className="type-hint mt-1 text-ink-2">You see the cost before anything runs.</p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {STARTER_SEARCHES.map((starter) => (
          <Button
            key={starter.id}
            variant="outline"
            size="sm"
            loading={working === starter.id}
            disabled={working !== null}
            onClick={() => void pick(starter.id)}
            className="rounded-full border-line-strong bg-paper-raised text-ink transition-colors duration-[var(--dur-move)] hover:border-flag hover:bg-paper-raised"
          >
            {starter.says}
          </Button>
        ))}
      </div>
      {failed ? (
        <p role="alert" className="type-hint mt-1 text-ink-2">
          That example could not be loaded. Choose a kind of business and a town yourself.
        </p>
      ) : null}
    </div>
  )
}
