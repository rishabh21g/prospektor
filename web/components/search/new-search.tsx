'use client'

import { useCallback, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useQueryClient } from '@tanstack/react-query'
import { MagnifyingGlass, WarningCircle } from '@phosphor-icons/react'
import { SearchMap } from '@/components/map/search-map'
import { StarterSearches } from '@/components/onboarding/starter-searches'
import { Button } from '@/components/wensity/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/wensity/dropdown-menu'
import { Select } from '@/components/wensity/select'
import { ApiError, isRefusal, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { resendVerification } from '@/lib/client/auth'
import { startSearch } from '@/lib/client/resources'
import { useBroaderCategories } from '@/lib/client/queries/onboarding'
import { useCategoryLabels, useDebounced, useEstimate, useOrgId, useRecentSearches, useRegionSearch } from '@/lib/client/queries/search'
import { creditsKey, useCredits, useMeta, useSession } from '@/lib/client/queries/session'
import { useSources } from '@/lib/client/queries/sources'
import { costLine, insufficientLine } from '@/lib/cost'
import { count, credits as creditWords, dayAgo, distance, listWords, pluralWords, shortPlace } from '@/lib/format'
import { coversLittleOf, type LngLat } from '@/lib/geo'
import { keyedSender, singleFlight } from '@/lib/idempotency'
import { categoryIds, draftFromSearch, draftToQuery, draftToRequest, hasWhat, hasWhere, LIMIT_CHOICES, MAX_CATEGORIES, widerRadius, type SearchDraft } from '@/lib/search-draft'
import { searchSentence, told, whereWords } from '@/lib/search-story'
import { enricherBudgets, enricherSources, GOOGLE_PLACES, readyForSearch, searchCalls, searchSources } from '@/lib/sources'
import type { RegionMatch, Search, SearchRequest } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { CategoryPicker } from './category-picker'
import { MoreOptions } from './more-options'
import { RegionPicker } from './region-picker'
import { SearchSteps, type FlowStepKey } from './search-steps'
import { rememberedSkip, rememberSkip, SiteStep, type SiteState } from './site-step'

interface Props {
  initial: SearchDraft
  /** Whether the address carried a limit; if not, a returning organisation gets its last one. */
  limitGiven: boolean
  tilesUrl: string | null
  /** The first-run page: larger questions and no shell around it. */
  welcome?: boolean
}

const noSubscription = () => () => {}

type FieldErrors = { what?: string; where?: string; limit?: string; google?: string }

const FIELD_OF: Record<string, keyof FieldErrors> = { categories: 'what', category: 'what', region: 'where', radius_km: 'where', limit: 'limit', sources: 'google', source_budgets: 'google' }

/** What a refused estimate says about the form, by the form's own field names. */
function estimateProblem(error: ApiError): Record<string, string> {
  if (Object.keys(error.fields).length > 0) return error.fields
  if (error.code === 'unknown_category') return { categories: error.message }
  if (error.code === 'region_not_found') return { region: error.message }
  return { region: error.message }
}

/** The six most used categories in the organisation's recent searches. */
function mostUsed(searches: Search[] | undefined): string[] {
  const uses = new Map<string, number>()
  for (const search of searches ?? []) for (const id of categoryIds(search.params)) uses.set(id, (uses.get(id) ?? 0) + 1)
  return [...uses.entries()].sort((a, b) => b[1] - a[1]).map(([id]) => id).slice(0, 6)
}

function PastSearchItem({ search, onPick }: { search: Search; onPick: () => void }) {
  const labels = useCategoryLabels(categoryIds(search.params))
  return (
    <DropdownMenuItem onClick={onPick}>
      <span className="min-w-0">
        <span className="block truncate">{searchSentence(search, told(search, labels))}</span>
        <span className="type-hint block text-ink-3">Searched {dayAgo(search.created_at)}</span>
      </span>
    </DropdownMenuItem>
  )
}

/** What, where, how many, the cost, and one button, under a stepper that follows the answers. */
export function NewSearch({ initial, limitGiven, tilesUrl, welcome = false }: Props) {
  const router = useRouter()
  const queryClient = useQueryClient()
  const orgId = useOrgId()
  const session = useSession()
  const meta = useMeta()
  const credits = useCredits()
  const unit = session.org?.settings.distance_unit ?? 'km'
  const ids = { what: useId(), where: useId(), many: useId() }

  const [draft, setDraft] = useState(initial)
  const [chosen, setChosen] = useState<RegionMatch | null>(null)
  const [errors, setErrors] = useState<FieldErrors>({})
  const [refusal, setRefusal] = useState<{ message: string; requestId: string | null; credits?: boolean } | null>(null)
  const [pending, setPending] = useState(false)
  const limitTouched = useRef(limitGiven)
  const siteRef = useRef<HTMLElement>(null)
  const whatRef = useRef<HTMLElement>(null)
  const whereRef = useRef<HTMLElement>(null)
  const costRef = useRef<HTMLDivElement>(null)

  const change = useCallback((patch: Partial<SearchDraft>) => {
    setDraft((current) => ({ ...current, ...patch }))
    setRefusal(null)
  }, [])

  // The website step opens on a fresh form, unless this viewer skipped it before; a carried description shows as used.
  const [chosenSite, setSite] = useState<SiteState>(initial.icp || initial.offer ? 'used' : hasWhat(initial) || hasWhere(initial) ? 'skipped' : 'open')
  // Read on every render (the server says no), so reopening the step, which forgets the skip, shows at once.
  const skippedBefore = useSyncExternalStore(noSubscription, rememberedSkip, () => false)
  const site: SiteState = chosenSite === 'open' && skippedBefore ? 'skipped' : chosenSite

  // The draft lives in the address, so it survives a reload, the back button and signing in again.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const text = draftToQuery(draft).toString()
      window.history.replaceState(null, '', `${window.location.pathname}${text ? `?${text}` : ''}`)
    }, 250)
    return () => window.clearTimeout(timer)
  }, [draft])

  const recent = useRecentSearches(20)
  const frequent = useMemo(() => mostUsed(recent.data), [recent.data])
  // The first three searches default to 50; after that, to whatever was used last.
  useEffect(() => {
    if (limitTouched.current || !recent.data || recent.data.length < 3) return
    limitTouched.current = true
    setDraft((current) => ({ ...current, limit: recent.data[0].params.limit ?? null }))
  }, [recent.data])

  // A place that came from the address has no geocoder record yet; ask for it once.
  const lookup = useRegionSearch(chosen === null && draft.place && !draft.moved ? draft.place : '')
  const place = chosen ?? lookup.data?.find((match) => match.name === draft.place) ?? null

  const labels = useCategoryLabels(draft.categories)
  const what = listWords(labels.map(pluralWords))
  const where = hasWhere(draft) ? whereWords(draft.moved ? 'the chosen point' : draft.place, draft.wholeArea ? null : draft.radiusKm, unit) : ''

  // A source on the organisation's own key is sent only while it is ready, and always with a cap on its requests.
  const sources = useSources().data
  const google = searchSources(sources)[0] ?? null
  const googleOn = draft.google && google !== null && readyForSearch(google)
  const googleCalls = googleOn ? searchCalls(google, draft.googleCalls) : null
  const enrichers = useMemo(() => enricherSources(sources), [sources])
  const enrichersOn = useMemo(() => enrichers.filter((source) => readyForSearch(source) && draft.enrichers.includes(source.name)), [enrichers, draft.enrichers])
  const request = useMemo(
    () => draftToRequest({ ...draft, google: googleOn, googleCalls, enrichers: enrichersOn.map((source) => source.name) }, enricherBudgets(enrichersOn, draft.limit)),
    [draft, googleOn, googleCalls, enrichersOn],
  )
  const settled = useDebounced(request, 400)
  const estimate = useEstimate(settled)
  const stale = estimate.isFetching || settled !== request
  // A 422 names the field at fault, or (unknown_category, region_not_found) only says which half is wrong.
  const estimateFields = estimate.error instanceof ApiError && estimate.error.status === 422 ? estimateProblem(estimate.error) : null
  const line = costLine({
    what, where, limit: draft.limit,
    estimate: estimate.data ?? null,
    failed: estimate.isError && !estimateFields,
    balance: credits?.balance ?? null,
    unitCost: credits?.costs.per_lead ?? null,
  })

  // Until the organisation has searched, the form asks two things and keeps the rest out of the way.
  const firstRun = welcome || recent.data?.length === 0
  const untouched = !hasWhat(draft) && !hasWhere(draft)

  // A search that would find nothing always has a way forward: a town, a wider circle, or a broader kind of business.
  // With Google named, the open data finding nothing does not end the search.
  const noneFound = line.kind === 'none_found' && !googleOn
  const onArea = place !== null && place.name === draft.place && !draft.moved
  const missesPlace = onArea && !draft.wholeArea && coversLittleOf(place.bbox, [place.lng, place.lat], draft.radiusKm)
  const wider = draft.wholeArea ? null : widerRadius(draft.radiusKm)
  const broader = useBroaderCategories(draft.categories, noneFound)
  const broaderWords = broader ? listWords(broader.labels.map(pluralWords)) : ''

  // The API refuses every search from an unconfirmed address when confirmation is required, whatever the balance.
  const awaitingVerification = meta.email_verification_required && !session.user.email_verified
  const center: LngLat | null = hasWhere(draft) ? [draft.lng!, draft.lat!] : null

  // One request at a time, and one Idempotency-Key for as long as the form is unchanged: a
  // double click or a retry replays the first search instead of starting a second.
  const [send] = useState(() => singleFlight(keyedSender((body: SearchRequest, key) => startSearch(body, key), isRefusal)))

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    if (pending) return
    const missing: FieldErrors = {}
    if (!hasWhat(draft)) missing.what = 'Choose a kind of business first.'
    if (!hasWhere(draft)) missing.where = 'Choose a place first.'
    setErrors(missing)
    if (missing.what || missing.where || !request) {
      ;(missing.what ? whatRef : whereRef).current?.scrollIntoView({ block: 'center' })
      ;(missing.what ? whatRef : whereRef).current?.querySelector('input')?.focus()
      return
    }
    setPending(true)
    setRefusal(null)
    try {
      const search = await send(request)
      queryClient.setQueryData(['search', orgId, search.id], search)
      void queryClient.invalidateQueries({ queryKey: ['searches', orgId] })
      void queryClient.invalidateQueries({ queryKey: creditsKey(orgId) })
      // The button stays working until the next page is on screen.
      router.push(`/app/searches/${search.id}`)
    } catch (error) {
      setPending(false)
      if (!(error instanceof ApiError)) return setRefusal({ message: UNREACHABLE_MESSAGE, requestId: null })
      if (error.status === 402) return setRefusal({ message: insufficientLine(error.details), requestId: null, credits: true })
      const found: FieldErrors = {}
      for (const [field, message] of Object.entries(error.fields)) {
        const target = FIELD_OF[field]
        if (target && !found[target]) found[target] = message
      }
      if (found.what || found.where || found.limit) {
        setErrors(found)
        ;(found.what ? whatRef : whereRef).current?.scrollIntoView({ block: 'center' })
        return
      }
      if (found.google) return setErrors(found)
      const wait = error.status === 429 && error.retryAfter ? ` Try again in ${error.retryAfter} seconds.` : ''
      setRefusal({ message: `${error.message}${wait}`, requestId: error.requestId })
    }
  }

  const [resent, setResent] = useState<string | null>(null)
  async function resend() {
    try {
      await resendVerification()
      setResent(`Sent to ${session.user.email}.`)
    } catch (error) {
      setResent(error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE)
    }
  }

  const question = welcome ? 'say text-ink' : 'font-display text-xl leading-7 tracking-[-0.025em] text-balance text-ink'
  const limitValue = draft.limit === null ? 'all' : String(draft.limit)
  const limitOptions = [
    ...LIMIT_CHOICES.map((value) => ({ value: String(value), label: count(value) })),
    ...(draft.limit !== null && !LIMIT_CHOICES.includes(draft.limit as (typeof LIMIT_CHOICES)[number]) ? [{ value: String(draft.limit), label: count(draft.limit) }] : []),
    { value: 'all', label: 'All in the area' },
  ]
  const past = (recent.data ?? []).slice(0, 5)
  const whereError = errors.where ?? estimateFields?.region ?? estimateFields?.radius_km
  const whatError = errors.what ?? estimateFields?.categories ?? estimateFields?.category
  const googleError = googleOn ? (errors.google ?? estimateFields?.sources ?? estimateFields?.source_budgets) : undefined
  const focusWhere = () => {
    whereRef.current?.scrollIntoView({ block: 'center' })
    whereRef.current?.querySelector('input')?.focus()
  }
  const step: FlowStepKey = site === 'open' ? 'site' : !hasWhat(draft) ? 'what' : !hasWhere(draft) ? 'where' : 'review'
  const goTo = (key: FlowStepKey) => {
    if (key === 'site') {
      if (site === 'skipped') {
        rememberSkip(false)
        setSite(draft.icp || draft.offer ? 'used' : 'open')
      }
      siteRef.current?.scrollIntoView({ block: 'start' })
      window.requestAnimationFrame(() => siteRef.current?.querySelector<HTMLElement>('input, textarea')?.focus())
    } else if (key === 'what') {
      whatRef.current?.scrollIntoView({ block: 'center' })
      whatRef.current?.querySelector('input')?.focus()
    } else if (key === 'where') focusWhere()
    else costRef.current?.scrollIntoView({ block: 'end' })
  }
  const limitControl = (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={ids.many} className="text-ink">
          Up to
        </label>
        <Select
          id={ids.many}
          options={limitOptions}
          value={limitValue}
          onValueChange={(value) => {
            limitTouched.current = true
            change({ limit: value === 'all' ? null : Number(value) })
            setErrors((current) => ({ ...current, limit: undefined }))
          }}
          selectSize="sm"
          fullWidth={false}
          triggerClassName="min-w-[9rem] border-line-control bg-paper-raised"
        />
        <span className="text-ink">businesses</span>
      </div>
      {errors.limit ? <p className="type-hint text-danger">{errors.limit}</p> : null}
    </section>
  )
  // A refused limit has to be seen, so it leaves the collapsed options.
  const limitInOptions = firstRun && !errors.limit
  const limitSummary = draft.limit === null ? 'all in the area' : `up to ${count(draft.limit)} businesses`
  const mapSummary = hasWhere(draft) ? `Searching ${where}.` : 'Choose a place and the area will be described here.'

  return (
    <div
      // From 1024px the page is one screen: the header and steps stay at the top, the cost bar at the
      // bottom, the map on the right, and only the questions scroll. The first-run page has a 57px bar.
      className={cn(
        'lg:grid lg:grid-cols-[460px_minmax(0,1fr)] lg:grid-rows-[minmax(0,1fr)]',
        welcome ? 'lg:h-[calc(100dvh-57px)]' : 'lg:min-h-0 lg:flex-1',
      )}
    >
      <SearchMap
        className="m-4 h-[220px] rounded-float border border-line sm:mx-6 sm:h-[280px] lg:order-2 lg:my-4 lg:ml-0 lg:mr-6 lg:h-auto"
        label="Map of the search area"
        summary={mapSummary}
        tilesUrl={tilesUrl}
        center={center}
        radiusKm={draft.wholeArea ? null : draft.radiusKm}
        bbox={draft.wholeArea ? (place?.bbox ?? null) : null}
        unit={unit}
        editable
        onCenterChange={([lng, lat]) => change({ lat: Number(lat.toFixed(5)), lng: Number(lng.toFixed(5)), moved: true, wholeArea: false, place: draft.place || 'Chosen point' })}
        onRadiusChange={(radiusKm) => change({ radiusKm })}
        preview={estimate.data?.candidates?.points}
      />

      <form
        onSubmit={submit}
        noValidate
        // Enter in a field chooses from its list; only the button starts a search.
        onKeyDown={(event) => {
          if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault()
        }}
        className="flex min-w-0 flex-col [--primitive-ring:var(--flag)] lg:order-1 lg:min-h-0 lg:border-r lg:border-line"
      >
        <SearchSteps current={step} done={{ site: site === 'used', what: hasWhat(draft), where: hasWhere(draft) }} onGo={goTo} className="sticky top-0 z-10 shrink-0 border-b border-line bg-paper px-4 sm:px-6" />
        <div className="flex-1 space-y-8 px-4 py-6 sm:px-6 lg:min-h-0 lg:overflow-y-auto lg:overscroll-contain [&>section]:scroll-mt-16 lg:[&>section]:scroll-mt-6">
          {welcome ? (
            <p className="text-ink-2">
              Say what and where, and you get a list of local businesses, each with the website, phone and email we can find.
              {credits && !awaitingVerification ? ` You have ${creditWords(credits.balance)}. Each business on a list uses ${creditWords(credits.costs.per_lead)}.` : ''}
            </p>
          ) : null}
          <SiteStep
            ref={siteRef}
            draft={draft}
            state={site}
            onState={setSite}
            onChange={change}
            question={question}
            onCategory={(id) => {
              if (draft.categories.includes(id) || draft.categories.length >= MAX_CATEGORIES) return
              change({ categories: [...draft.categories, id] })
              setErrors((current) => ({ ...current, what: undefined }))
            }}
            onPlace={(match) => {
              setChosen(match)
              setErrors((current) => ({ ...current, where: undefined }))
              change({ place: match.name, lat: match.lat, lng: match.lng, moved: false, wholeArea: false })
            }}
          />

          <section ref={whatRef} className="space-y-3">
            <h2 id={ids.what} className={question}>
              What kind of business are you looking for?
            </h2>
            <CategoryPicker
              value={draft.categories}
              onChange={(categories) => {
                change({ categories })
                setErrors((current) => ({ ...current, what: undefined }))
              }}
              frequent={frequent}
              area={center ? { lat: center[1], lng: center[0], radius_km: draft.wholeArea ? null : draft.radiusKm } : null}
              error={whatError}
              labelId={ids.what}
            />
          </section>

          <section ref={whereRef} className={cn('space-y-3 transition-opacity duration-[var(--dur-move)]', !hasWhat(draft) && !hasWhere(draft) && 'opacity-60')}>
            <h2 id={ids.where} className={question}>
              Where should we look?
            </h2>
            <RegionPicker
              draft={draft}
              chosen={place}
              unit={unit}
              labelId={ids.where}
              error={whereError}
              onPlace={(match) => {
                setChosen(match)
                setErrors((current) => ({ ...current, where: undefined }))
                change({ place: match.name, lat: match.lat, lng: match.lng, moved: false, wholeArea: false })
              }}
              onClear={() => {
                setChosen(null)
                change({ place: '', lat: null, lng: null, moved: false, wholeArea: false })
              }}
              onRadius={(radiusKm) => change({ radiusKm })}
              onWholeArea={(wholeArea) => change({ wholeArea })}
            />
          </section>

          {firstRun && untouched ? (
            <StarterSearches
              onPick={({ categoryId, place: match }) => {
                setChosen(match)
                setErrors({})
                change({ categories: [categoryId], place: match.name, lat: match.lat, lng: match.lng, moved: false, wholeArea: false })
              }}
            />
          ) : null}

          {limitInOptions ? null : limitControl}

          <MoreOptions
            draft={draft}
            onChange={change}
            features={meta.features}
            costs={credits?.costs ?? null}
            limit={limitInOptions ? { control: limitControl, summary: limitSummary } : undefined}
            enrichers={enrichers}
            ownKey={google ? { source: google, calls: googleCalls, estimate: estimate.data?.provider_calls.find((calls) => calls.source === GOOGLE_PLACES) } : undefined}
          />
          {googleError ? <p role="alert" className="type-hint text-danger">{googleError}</p> : null}

          {past.length > 0 ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="link" size="sm" className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
                  Start from a past search
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="w-80 max-w-[calc(100vw-2rem)]">
                {past.map((search) => (
                  <PastSearchItem
                    key={search.id}
                    search={search}
                    onPick={() => {
                      limitTouched.current = true
                      setChosen(null)
                      setErrors({})
                      setDraft(draftFromSearch(search.params, search.region ?? null))
                      setSite(search.params.icp || search.params.offer ? 'used' : 'skipped')
                    }}
                  />
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          ) : null}
        </div>

        <div ref={costRef} className="sticky bottom-0 z-10 shrink-0 space-y-3 border-t border-line bg-paper-raised px-4 py-4 shadow-[0_-8px_24px_-16px_color-mix(in_srgb,var(--ink)_30%,transparent)] max-sm:bottom-[calc(3.5rem+env(safe-area-inset-bottom))] sm:px-6" data-testid="cost">
          {awaitingVerification ? (
            <div className="space-y-3">
              <p className="text-ink">Confirm your email to get your {count(meta.signup_credits)} starting credits.</p>
              <p className="type-hint text-ink-2" role="status">{resent ?? `We sent a link to ${session.user.email}.`}</p>
              <Button type="button" variant="outline" onClick={resend} className="rounded-full">
                Send again
              </Button>
            </div>
          ) : (
            <>
              <div aria-live="polite" className="min-h-10 space-y-0.5 text-sm leading-5">
                {refusal ? (
                  <p role="alert" className="flex items-start gap-2 text-danger">
                    <WarningCircle aria-hidden="true" className="mt-[3px] size-4 shrink-0" />
                    <span>
                      {refusal.message}{' '}
                      {refusal.credits ? (
                        <Link href="/app/settings/usage" className="underline underline-offset-2">
                          See your credits
                        </Link>
                      ) : null}
                      {refusal.requestId ? <span className="type-hint block text-ink-3">Request {refusal.requestId}</span> : null}
                    </span>
                  </p>
                ) : line.lines.length > 0 ? (
                  line.lines.map((sentence, index) => (
                    <p key={index} className={cn(index === 0 ? 'text-ink-2' : 'text-ink', 'transition-opacity duration-[var(--dur-instant)]', stale && 'opacity-60')}>
                      {sentence}
                    </p>
                  ))
                ) : null}
                {noneFound && !refusal ? <p className="text-ink-2">Nothing has been spent.</p> : null}
                {line.kind === 'none_found' && googleOn && !refusal ? <p className="text-ink-2">{google.label} will still be asked.</p> : null}
                {welcome && line.kind === 'ready' && !refusal ? (
                  <p className="type-hint text-ink-2">Businesses appear as they are found. When the search finishes you can review the list and download it as a CSV.</p>
                ) : null}
                {refusal || line.lines.length > 0 ? null : (
                  <p className="text-ink-2">{hasWhat(draft) ? 'Choose a place to see what this will cost.' : 'Choose what and where to see what this will cost. Nothing is spent until you start.'}</p>
                )}
              </div>
              {line.kind === 'too_costly' && line.fitLimit !== null && !refusal ? (
                <Button
                  type="button"
                  onClick={() => {
                    limitTouched.current = true
                    change({ limit: line.fitLimit })
                  }}
                  className="rounded-full max-sm:w-full"
                >
                  Search for up to {count(line.fitLimit)}
                </Button>
              ) : noneFound && !refusal ? (
                <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                  {missesPlace ? (
                    <Button type="button" onClick={focusWhere} className="rounded-full max-sm:w-full">
                      Choose a town or city in {shortPlace(draft.place)}
                    </Button>
                  ) : wider !== null ? (
                    <Button type="button" onClick={() => change({ radiusKm: wider })} className="rounded-full max-sm:w-full">
                      Widen to {distance(wider, unit)}
                    </Button>
                  ) : !broader ? (
                    <Button type="button" onClick={focusWhere} className="rounded-full max-sm:w-full">
                      Choose another place
                    </Button>
                  ) : null}
                  {broader ? (
                    <Button type="button" variant={missesPlace || wider !== null ? 'outline' : 'default'} onClick={() => change({ categories: broader.ids })} className="rounded-full max-sm:w-full">
                      Look for all {broaderWords}
                    </Button>
                  ) : null}
                </div>
              ) : line.kind === 'no_credits' ? (
                <Button type="button" variant="outline" onClick={() => router.push('/app/settings/usage')} className="rounded-full max-sm:w-full">
                  See your credits
                </Button>
              ) : (
                <Button type="submit" loading={pending} disabled={noneFound || (line.kind === 'incomplete' && estimateFields !== null)} leftIcon={<MagnifyingGlass aria-hidden="true" weight="bold" />} className="rounded-full max-sm:w-full">
                  Find businesses
                </Button>
              )}
            </>
          )}
        </div>
      </form>
    </div>
  )
}
