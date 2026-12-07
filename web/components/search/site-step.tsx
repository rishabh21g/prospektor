'use client'

import { forwardRef, useEffect, useId, useRef, useState } from 'react'
import { Globe } from '@phosphor-icons/react'
import { useQueries } from '@tanstack/react-query'
import { Alert } from '@/components/wensity/alert'
import { Button } from '@/components/wensity/button'
import { Field, FieldControl } from '@/components/wensity/field'
import { Input } from '@/components/wensity/input'
import { Progress } from '@/components/wensity/progress'
import { icpFailure, icpFinished, icpStartError, useIcpJob, useStartIcp } from '@/lib/client/queries/icp'
import { useOrgId } from '@/lib/client/queries/search'
import { resolveRegions, searchCategories } from '@/lib/client/resources'
import { shortPlace } from '@/lib/format'
import { MAX_CATEGORIES, PITCH_MAX, type SearchDraft } from '@/lib/search-draft'
import type { Category, IcpJob, IcpProfile, RegionMatch } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { fieldFrame } from './field'

/** Open: asking for the address. Used: the description is in the form. Skipped: folded to one line. */
export type SiteState = 'open' | 'used' | 'skipped'

const TEN_MINUTES = 10 * 60_000
const SKIP_KEY = 'pk-new-search-skip-site'
const CHIP = 'rounded-full border-line-strong text-ink-2 hover:border-flag hover:bg-transparent hover:text-ink'
// Wensity's input frame reads these variables: the control line on raised paper.
const INPUT = '[--background:var(--paper-raised)] [--border:var(--line-control)]'
const TEXTAREA = 'block min-h-28 w-full resize-y rounded-control border px-3.5 py-2.5 text-sm leading-relaxed text-ink outline-none placeholder:text-ink-3'

/** Whether this viewer folded the step before; a convenience, so storage failing only means it opens. */
export function rememberedSkip(): boolean {
  try {
    return window.localStorage.getItem(SKIP_KEY) === '1'
  } catch {
    return false
  }
}

export function rememberSkip(skip: boolean) {
  try {
    if (skip) window.localStorage.setItem(SKIP_KEY, '1')
    else window.localStorage.removeItem(SKIP_KEY)
  } catch {
    // Private windows and blocked storage: the step just opens next time.
  }
}

const hostOf = (url: string) => {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

/** The profile's kinds of business and places, looked up in the real lists; words that match nothing are dropped. */
function useSuggestions(profile: IcpProfile | null | undefined) {
  const orgId = useOrgId()
  const words = (profile?.target_categories ?? []).slice(0, 6)
  const places = (profile?.target_regions ?? []).slice(0, 4)
  const categories = useQueries({
    queries: words.map((word) => ({
      queryKey: ['categories', orgId, { q: word, area: null }],
      queryFn: ({ signal }: { signal: AbortSignal }) => searchCategories({ q: word, limit: 1 }, signal).then((page) => page.data),
      staleTime: TEN_MINUTES,
      // A word that matches nothing is dropped, not asked again.
      retry: false,
    })),
  })
  const regions = useQueries({
    queries: places.map((place) => ({
      queryKey: ['regions', orgId, place.toLowerCase()],
      queryFn: ({ signal }: { signal: AbortSignal }) => resolveRegions(place, signal).then((page) => page.data),
      staleTime: TEN_MINUTES,
      // A word that matches nothing is dropped, not asked again.
      retry: false,
    })),
  })
  const found = <T extends { id?: string; name?: string }>(lists: (T[] | undefined)[], key: (item: T) => string) => {
    const seen = new Set<string>()
    return lists.flatMap((list) => (list?.[0] ? [list[0]] : [])).filter((item) => !seen.has(key(item)) && seen.add(key(item)))
  }
  return {
    categories: found<Category>(categories.map((query) => query.data as Category[] | undefined), (item) => item.id),
    regions: found<RegionMatch>(regions.map((query) => query.data as RegionMatch[] | undefined), (item) => item.name),
  }
}

interface Props {
  draft: SearchDraft
  state: SiteState
  onState: (state: SiteState) => void
  onChange: (patch: Partial<SearchDraft>) => void
  onCategory: (id: string) => void
  onPlace: (place: RegionMatch) => void
  question: string
}

/** Step 01: read the user's own website and fill who they sell to, what they offer and the tone. Optional. */
export const SiteStep = forwardRef<HTMLElement, Props>(function SiteStep({ draft, state, onState, onChange, onCategory, onPlace, question }, ref) {
  const ids = { title: useId(), icp: useId(), offer: useId(), tone: useId() }
  const [url, setUrl] = useState('')
  const [jobId, setJobId] = useState<string | null>(null)
  const [first, setFirst] = useState<IcpJob | undefined>(undefined)
  const start = useStartIcp()
  const job = useIcpJob(jobId, first)
  const current = job.data
  const reading = jobId !== null && !icpFinished(current) && !job.isError
  const failed = current?.status === 'failed' ? icpFailure(current.error) : job.isError ? 'This reading has expired. Read the site again.' : null
  const profile = current?.status === 'done' ? current.profile : null
  const suggestions = useSuggestions(profile)
  const applied = useRef<string | null>(null)

  // A finished reading fills the form once; what the user types afterwards is theirs.
  useEffect(() => {
    if (current?.status !== 'done' || applied.current === current.id) return
    applied.current = current.id
    onChange({
      icp: (current.icp ?? '').slice(0, PITCH_MAX.icp),
      offer: (current.profile?.offer ?? '').slice(0, PITCH_MAX.offer),
      tone: (current.profile?.tone ?? '').slice(0, PITCH_MAX.tone),
    })
    onState('used')
  }, [current, onChange, onState])

  async function read(event?: React.FormEvent) {
    event?.preventDefault()
    if (!url.trim() || reading) return
    try {
      const started = await start.mutateAsync(url.trim())
      setFirst(started)
      setJobId(started.id)
    } catch {
      // Shown from start.error below.
    }
  }

  const skip = () => {
    setJobId(null)
    rememberSkip(true)
    onState('skipped')
  }
  const reopen = () => {
    rememberSkip(false)
    onState(draft.icp || draft.offer ? 'used' : 'open')
  }

  const pages = current?.pages_read ?? 0
  const host = current ? hostOf(current.url) : ''

  return (
    <section ref={ref} aria-labelledby={ids.title} className="space-y-4">
      <p aria-hidden="true" className="eyebrow text-ink-3">01 · Your website</p>
      {state === 'skipped' ? (
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h2 id={ids.title} className="font-medium text-ink">
            Start from your website <span className="text-ink-3">(skipped)</span>
          </h2>
          <Button type="button" variant="link" size="sm" onClick={reopen} className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
            {draft.icp || draft.offer ? 'Show the description' : 'Read my website'}
          </Button>
        </div>
      ) : (
        <>
          <div className="space-y-1">
            <h2 id={ids.title} className={question}>
              Start from your website
            </h2>
            <p className="text-ink-2">Prospektor reads your site and describes who buys from you, to score each business and write openers. Optional, and free.</p>
          </div>

          {state === 'open' ? (
            <div className="space-y-3">
              {reading ? (
                <div role="status" className="space-y-2">
                  <p className="text-ink">
                    Reading {host || 'your site'}
                    <span className="font-mono text-xs tabular text-ink-2"> · {pages === 1 ? '1 page' : `${pages} pages`} read</span>
                  </p>
                  <Progress
                    indeterminate
                    size="sm"
                    tone="brand"
                    label={`Reading ${host || 'your site'}`}
                    className="[--primitive-control-solid:var(--flag)] [&>div:last-child]:h-1 [&>div:last-child]:bg-line"
                  />
                  <Button type="button" variant="link" size="sm" onClick={() => setJobId(null)} className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
                    Stop and fill it in myself
                  </Button>
                </div>
              ) : (
                <>
                  {failed ? <Alert variant="warning" density="compact" title={failed} /> : null}
                  <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
                    <Input
                      type="url"
                      inputMode="url"
                      autoComplete="url"
                      aria-label="Your website"
                      placeholder="yourcompany.com"
                      value={url}
                      onChange={(event) => {
                        setUrl(event.target.value)
                        start.reset()
                      }}
                      onKeyDown={(event) => {
                        // The form ignores Enter in its fields; here Enter reads the site.
                        if (event.key === 'Enter') {
                          event.preventDefault()
                          void read()
                        }
                      }}
                      leftIcon={<Globe aria-hidden="true" className="size-4" />}
                      error={start.isError ? icpStartError(start.error) : undefined}
                      containerClassName="flex-1"
                      className={INPUT}
                    />
                    <Button type="button" variant="outline" onClick={() => void read()} loading={start.isPending} disabled={!url.trim()} className="rounded-full">
                      Read my site
                    </Button>
                  </div>
                  <Button type="button" variant="link" size="sm" onClick={skip} className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
                    Skip this step
                  </Button>
                </>
              )}
            </div>
          ) : (
            <div className="space-y-5">
              {current?.status === 'done' ? (
                <Alert
                  variant="success"
                  density="compact"
                  title={`Read ${pages === 1 ? '1 page' : `${pages} pages`} of ${host}.`}
                  description={current.generated_by === 'heuristic' ? 'Written from the page text without a model, so check it reads right.' : 'Check it reads right; you can change any of it.'}
                />
              ) : null}
              <Field id={ids.icp} label="Who buys from you" description="Used to score each business and to write openers." optional>
                <FieldControl asChild>
                  <textarea
                    value={draft.icp}
                    maxLength={PITCH_MAX.icp}
                    onChange={(event) => onChange({ icp: event.target.value })}
                    rows={4}
                    className={cn(TEXTAREA, fieldFrame())}
                  />
                </FieldControl>
              </Field>
              <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_200px]">
                <Input id={ids.offer} label="What you offer" value={draft.offer} maxLength={PITCH_MAX.offer} onChange={(event) => onChange({ offer: event.target.value })} className={INPUT} />
                <Input id={ids.tone} label="Tone" placeholder="friendly and professional" value={draft.tone} maxLength={PITCH_MAX.tone} onChange={(event) => onChange({ tone: event.target.value })} className={INPUT} />
              </div>
              {suggestions.categories.length > 0 || suggestions.regions.length > 0 ? (
                <div className="space-y-3">
                  {suggestions.categories.length > 0 ? (
                    <div className="space-y-2">
                      <p className="text-[13px] text-ink-2">Your site suggests looking for</p>
                      <div className="flex flex-wrap gap-2">
                        {suggestions.categories.map((category) => {
                          const added = draft.categories.includes(category.id)
                          return (
                            <Button
                              key={category.id}
                              type="button"
                              variant="outline"
                              size="sm"
                              aria-pressed={added}
                              disabled={added || draft.categories.length >= MAX_CATEGORIES}
                              onClick={() => onCategory(category.id)}
                              className={cn(CHIP, added && 'border-flag text-flag-text')}
                            >
                              {category.label}
                            </Button>
                          )
                        })}
                      </div>
                    </div>
                  ) : null}
                  {suggestions.regions.length > 0 ? (
                    <div className="space-y-2">
                      <p className="text-[13px] text-ink-2">in</p>
                      <div className="flex flex-wrap gap-2">
                        {suggestions.regions.map((region) => {
                          const chosen = draft.place === region.name && !draft.moved
                          return (
                            <Button
                              key={region.name}
                              type="button"
                              variant="outline"
                              size="sm"
                              aria-pressed={chosen}
                              disabled={chosen}
                              onClick={() => onPlace(region)}
                              className={cn(CHIP, 'max-w-full', chosen && 'border-flag text-flag-text')}
                            >
                              <span className="truncate">{shortPlace(region.name)}</span>
                            </Button>
                          )
                        })}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
              <Button
                type="button"
                variant="link"
                size="sm"
                onClick={() => {
                  setJobId(null)
                  onState('open')
                }}
                className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag"
              >
                Read another site
              </Button>
            </div>
          )}
        </>
      )}
    </section>
  )
})
