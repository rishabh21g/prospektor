'use client'

import { memo, useCallback, useMemo, useRef, useState, useSyncExternalStore, type ComponentProps } from 'react'
import Link from 'next/link'
import { EyeSlash, MapTrifold, ShareNetwork } from '@phosphor-icons/react'
import { useQuery } from '@tanstack/react-query'
import { LeadsPanel } from '@/components/leads/leads-panel'
import { SearchMap } from '@/components/map/search-map'
import { ShareDialog } from '@/components/share/share-dialog'
import type { MapPin } from '@/components/map/map-canvas'
import { LinkButton } from '@/components/shell/link-button'
import { PageHeader } from '@/components/shell/page-header'
import { Alert } from '@/components/wensity/alert'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { RadioGroup, RadioOption } from '@/components/wensity/radio-group'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { cancelSearch, listExports } from '@/lib/client/resources'
import { useCategoryLabels, useOrgId } from '@/lib/client/queries/search'
import { useSession } from '@/lib/client/queries/session'
import { businesses, count, day } from '@/lib/format'
import { destination } from '@/lib/geo'
import { categoryIds, draftFromSearch, draftToQuery } from '@/lib/search-draft'
import { searchSentence, stateWord, stepOf, told, type StepKey } from '@/lib/search-story'
import { proposedTitle } from '@/lib/share'
import { createHoverStore, createSelectionStore, isEmpty, NOTHING, selectedCount, type HoverStore, type SelectionStore } from '@/lib/selection'
import type { Lead, LeadsPage, Search } from '@/lib/types/api'
import { SkeletonTable } from '@/components/wensity/skeleton'
import { ProgressBlock } from './progress-block'
import { useSearchLive } from './use-search-live'

interface Props {
  initial: Search
  initialLeads?: { page: LeadsPage; viewKey: string }
  tilesUrl: string | null
}

function StopDialog({ search, open, onClose, onStopping }: { search: Search; open: boolean; onClose: () => void; onStopping: () => void }) {
  const toasts = useToastManager()
  const [keep, setKeep] = useState('keep')
  const [busy, setBusy] = useState(false)
  const found = search.progress.leads

  async function stop() {
    if (busy) return
    setBusy(true)
    try {
      await cancelSearch(search.id, keep === 'keep')
      onStopping()
      onClose()
    } catch (error) {
      // Already ended is not a failure: the page is about to show the result.
      if (error instanceof ApiError && error.code === 'search_not_cancellable') onClose()
      else toasts.add({ title: 'The search was not stopped.', description: error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE, type: 'error' })
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent variant="confirmation">
        <DialogHeader>
          <DialogTitle>Stop this search now?</DialogTitle>
          <DialogDescription>{found ? `${businesses(found)} found so far.` : 'Nothing has been found yet.'}</DialogDescription>
        </DialogHeader>
        <DialogBody>
          <RadioGroup value={keep} onValueChange={(value) => setKeep(String(value))} radioSize="sm" aria-label="What to do with what was found">
            <RadioOption value="keep" label="Keep what was found" description="You are charged only for the businesses that are kept." />
            <RadioOption value="discard" label="Discard it" description="Nothing from this search is kept." />
          </RadioGroup>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} className="rounded-full">Keep searching</Button>
          <Button onClick={stop} loading={busy} className="rounded-full">Stop search</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

const useSelection = (store: SelectionStore) => useSyncExternalStore(store.subscribe, store.get, () => NOTHING)

/* The three below read the selection or the hovered row themselves. The page does not, so a tick
   or a pointer moving over the table re-renders a button, a line and the map frame, not the page. */

function SendButton({ store, found, onClick }: { store: SelectionStore; found: number; onClick: () => void }) {
  const selection = useSelection(store)
  const chosen = selectedCount(selection, null)
  return <Button onClick={onClick} className="rounded-full">{isEmpty(selection) ? `Send ${businesses(found)}` : chosen === null ? 'Send everything selected' : `Send ${count(chosen)} selected`}</Button>
}

function TickHint({ store }: { store: SelectionStore }) {
  return isEmpty(useSelection(store)) ? <p className="text-ink-2">Tick the ones you want, or keep them all.</p> : null
}

const HoverMap = memo(function HoverMap({ hover, ...map }: Omit<ComponentProps<typeof SearchMap>, 'focusId' | 'onPinHover'> & { hover: HoverStore }) {
  const focusId = useSyncExternalStore(hover.subscribe, hover.get, () => null)
  return <SearchMap {...map} focusId={focusId} onPinHover={hover.set} />
})

/** One page for the whole life of a search: the header changes, the page does not reload. */
export function SearchView({ initial, initialLeads, tilesUrl }: Props) {
  const orgId = useOrgId()
  const unit = useSession().org?.settings.distance_unit ?? 'km'
  const { search, events, fetching, connection, rowsCue, running, markStopping } = useSearchLive(initial)
  // Scoring ran on rules alone because no model is configured; the search says so while it runs.
  const aiOff = useMemo(() => events.some((event) => event.type === 'search.warning' && event.data?.code === 'ai_off'), [events])
  const words = told(search, useCategoryLabels(categoryIds(search.params)), unit)
  const sentence = searchSentence(search, words)

  const [store] = useState(() => createSelectionStore())
  const [hover] = useState(createHoverStore)
  const [rows, setRows] = useState<Lead[]>([])
  const [stopping, setStopping] = useState(false)
  const [sendRequest, setSendRequest] = useState(0)
  const [mapShown, setMapShown] = useState(true)
  const [sharing, setSharing] = useState(false)
  const table = useRef<HTMLDivElement>(null)

  // The map's switch, beside the summary and again in the table's toolbar, which stays in view.
  const mapSwitch = (
    <Button variant="ghost" size="sm" onClick={() => setMapShown((shown) => !shown)} aria-pressed={mapShown} className="rounded-full">
      {mapShown ? <EyeSlash aria-hidden="true" /> : <MapTrifold aria-hidden="true" />}
      {mapShown ? 'Hide map' : 'Show map'}
    </Button>
  )

  // The step last known, kept when a stage arrives that this build has no name for.
  const [lastStep, setLastStep] = useState<StepKey | null>(null)
  const step = stepOf(search.progress.stage)
  if (step && step !== lastStep) setLastStep(step)

  // Independent of the rows and the search itself: asked for alongside them.
  const exports = useQuery({
    queryKey: ['exports', orgId, { search: search.id }],
    queryFn: ({ signal }) => listExports({ search_id: search.id, limit: 1 }, signal).then((page) => page.data),
  })
  const lastExport = exports.data?.[0]

  const found = search.progress.leads ?? 0
  const kept = search.status === 'done' || search.status === 'partial'
  const ready = typeof search.progress.leads === 'number' && search.status !== 'failed' && search.status !== 'cancelled'
  const word = stateWord(search, Boolean(lastExport))

  const pins = useMemo<MapPin[]>(() => rows.map((row) => ({ id: row.id, lat: row.lat, lng: row.lng })), [rows])
  const onRows = useCallback((next: Lead[]) => setRows(next), [])
  const openFromMap = useCallback((id: string) => {
    const query = new URLSearchParams(window.location.search)
    query.set('lead', id)
    window.history.pushState(null, '', `${window.location.pathname}?${query}`)
  }, [])

  const draft = draftFromSearch(search.params, search.region ?? null)
  const again = `/app/searches/new?${draftToQuery(draft)}`
  const reach = search.region?.radius_km ?? null
  const nearby = search.region && reach !== null
    ? (() => {
        const [lng, lat] = destination([search.region.lng, search.region.lat], reach * 2, 90)
        return `/app/searches/new?${draftToQuery({ ...draft, lat: Number(lat.toFixed(5)), lng: Number(lng.toFixed(5)), moved: true })}`
      })()
    : undefined
  const wider = `/app/searches/new?${draftToQuery({ ...draft, radiusKm: Math.max(10, draft.radiusKm * 2), wholeArea: false })}`

  // Stable while their values are: the map and the table skip the renders a progress event causes.
  const [lng, lat] = search.region ? [search.region.lng, search.region.lat] : [null, null]
  const center = useMemo<[number, number] | null>(() => (lng === null || lat === null ? null : [lng, lat]), [lng, lat])
  const askToSend = useCallback(() => setSendRequest((n) => n + 1), [])
  const verified = Boolean(search.params.verify || search.params.only_verified)
  const [withEmail, withVerified, withPhone] = kept ? [search.summary?.with_email, search.summary?.verified, search.summary?.with_phone] : []
  const quick = useMemo(
    () => [
      { key: 'has_email' as const, label: 'Has email', count: withEmail },
      ...(verified ? [{ key: 'verified' as const, label: 'Verified', count: withVerified }] : []),
      { key: 'has_phone' as const, label: 'Has phone', count: withPhone },
    ],
    [verified, withEmail, withVerified, withPhone],
  )

  return (
    <>
      <PageHeader
        sticky
        title={word}
        context={sentence}
        back={{ href: '/app/searches', label: 'Searches' }}
        action={kept && found > 0 ? <SendButton store={store} found={found} onClick={askToSend} /> : undefined}
      />
      {/* The header is sticky from 768px and 122px tall here (back link, title, context) plus its line. */}
      <div className="md:[--sticky-top:calc(7.625rem+1px)] xl:grid xl:grid-cols-[minmax(0,1fr)_minmax(320px,32%)]">
        {search.region && mapShown ? (
          <HoverMap
            className="mx-4 mt-4 h-[220px] rounded-float border border-line sm:mx-6 sm:h-[280px] xl:sticky xl:top-[calc(var(--sticky-top)+1rem)] xl:order-2 xl:my-4 xl:ml-0 xl:mr-6 xl:h-[calc(100dvh-var(--sticky-top)-2rem)]"
            label={`Map of ${sentence}`}
            summary={`${sentence}.`}
            tilesUrl={tilesUrl}
            center={center}
            radiusKm={reach}
            bbox={reach === null ? search.region.bbox : null}
            unit={unit}
            pins={pins}
            hover={hover}
            onPinClick={openFromMap}
          />
        ) : (
          <div aria-hidden="true" className="hidden xl:order-2 xl:block" />
        )}

        <div className="min-w-0 xl:order-1">
          <div className="space-y-5 px-4 py-6 sm:px-6">
            <h2 className="sr-only">{sentence}</h2>
            <p className="text-ink-2 sm:hidden">{sentence}</p>
            <ProgressBlock search={search} words={words} running={running} connection={connection} current={step ?? lastStep} fetching={fetching} />
            {aiOff ? (
              <Alert
                variant="neutral"
                density="compact"
                title="Scores are rule-based"
                description={
                  <>
                    Add an AI key in{' '}
                    <Link href="/app/settings/sources" className="underline decoration-line-strong underline-offset-2 hover:decoration-flag">
                      Settings → Sources
                    </Link>{' '}
                    to score with a model.
                  </>
                }
                className="max-w-[640px]"
              />
            ) : null}

            {lastExport && kept ? (
              <p className="text-ink-2">
                Downloaded on {day(lastExport.created_at)}. Next: {nearby ? 'search the next area over, or ' : ''}connect a tool so the next send is one click.
              </p>
            ) : null}

            <div className="flex flex-wrap items-center gap-2">
              {running ? (
                <>
                  {ready ? (
                    <Button variant="outline" size="sm" onClick={() => table.current?.scrollIntoView({ block: 'start' })} className="rounded-full">
                      Review what we have so far
                    </Button>
                  ) : null}
                  <Button variant="ghost" size="sm" disabled={search.status === 'cancelling'} onClick={() => setStopping(true)} className="rounded-full">
                    {search.status === 'cancelling' ? 'Stopping…' : 'Stop search'}
                  </Button>
                </>
              ) : search.status === 'failed' ? (
                <LinkButton href={again}>Run it again</LinkButton>
              ) : found === 0 ? (
                <>
                  <LinkButton href={wider}>Widen the area</LinkButton>
                  <LinkButton href={again} variant="outline">Change the search</LinkButton>
                </>
              ) : (
                <>
                  <LinkButton href={again} variant="outline" size="sm">Search again</LinkButton>
                  {nearby ? <LinkButton href={nearby} variant="ghost" size="sm">Search again nearby</LinkButton> : null}
                  {kept ? (
                    <Button variant="ghost" size="sm" onClick={() => setSharing(true)} className="rounded-full">
                      <ShareNetwork aria-hidden="true" />
                      Share
                    </Button>
                  ) : null}
                </>
              )}
              {search.region ? mapSwitch : null}
            </div>
            {search.status === 'failed' || (kept && found === 0) ? <p className="type-hint text-ink-2">No credits were used.</p> : null}
            {kept && found > 0 ? <TickHint store={store} /> : null}
          </div>

          <div ref={table} className="scroll-mt-2">
            {ready && (running || found > 0) ? (
              <LeadsPanel
                searchId={search.id}
                initial={initialLeads}
                ready={ready}
                running={running}
                scored={Boolean(search.params.icp)}
                store={store}
                quick={quick}
                rowsCue={rowsCue}
                onRows={onRows}
                hover={hover}
                sendRequest={sendRequest}
                toolbarEnd={search.region ? mapSwitch : undefined}
                nextSearchHref={nearby}
                emptySays="Nothing here yet."
                label={`Businesses found: ${sentence}`}
                tableKind="search"
              />
            ) : running ? (
              <div className="space-y-3 border-t border-line px-4 py-5 sm:px-6" data-testid="leads-pending">
                <p className="type-hint text-ink-2">The businesses will be listed here as they are found.</p>
                <SkeletonTable rows={6} columns={5} aria-hidden="true" />
              </div>
            ) : null}
          </div>
        </div>
      </div>
      <StopDialog search={search} open={stopping} onClose={() => setStopping(false)} onStopping={markStopping} />
      {kept ? <ShareDialog target={{ search_id: search.id }} title={proposedTitle(sentence)} open={sharing} onClose={() => setSharing(false)} /> : null}
    </>
  )
}
