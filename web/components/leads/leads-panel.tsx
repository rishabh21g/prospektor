'use client'

import { memo, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { useQueryClient, type InfiniteData } from '@tanstack/react-query'
import { SlidersHorizontal, Columns, EnvelopeSimple, FunnelSimple, Globe, MagnifyingGlass, Phone, SealCheck, type Icon } from '@phosphor-icons/react'
import { Empty, LoadError } from '@/components/shell/states'
import { Badge } from '@/components/wensity/badge'
import { Button } from '@/components/wensity/button'
import { Checkbox } from '@/components/wensity/checkbox'
import { DialogConfirmation } from '@/components/wensity/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/wensity/dropdown-menu'
import { Input } from '@/components/wensity/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/wensity/popover'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { leadsKey, useLeads, useLeadsTotal } from '@/lib/client/queries/leads'
import { useDebounced, useOrgId } from '@/lib/client/queries/search'
import { bulkLeads } from '@/lib/client/resources'
import { useStoredPreference } from '@/lib/client/storage'
import { activeFilterCount, nextSort, viewKey } from '@/lib/filters'
import { businesses, count, sourceName } from '@/lib/format'
import { mergePages, withoutRows } from '@/lib/pages'
import { countLine } from '@/lib/pending'
import { isEmpty, isSelected, NOTHING, selectedCount, toApiSelection, type HoverStore, type SelectionStore } from '@/lib/selection'
import type { ExportSelection, Lead, LeadSelection, LeadFilter, LeadsPage } from '@/lib/types/api'
import { PILLS } from '@/components/settings/look'
import { cn } from '@/lib/utils'
import { LeadSheet } from './lead-sheet'
import { COLUMNS, LeadsTable, type ColumnId, type Density } from './leads-table'
import { SendDialog, type SendTarget } from './send-dialog'
import { useLeadsView } from './use-leads-view'

interface QuickFilter {
  key: 'has_email' | 'verified' | 'has_phone' | 'has_website'
  label: string
  count?: number | null
}

const QUICK_ICON: Record<QuickFilter['key'], Icon> = { has_email: EnvelopeSimple, verified: SealCheck, has_phone: Phone, has_website: Globe }

export interface LeadsPanelProps {
  /** Controls of the page that sit at the end of the toolbar, which stays in view (the map's switch). */
  toolbarEnd?: React.ReactNode
  /** Inside a search the rows are that search's; without it, every lead in the organisation. */
  searchId?: string
  /** The first page as the server rendered it, with the view it was fetched for. */
  initial?: { page: LeadsPage; viewKey: string }
  /** False until the search has stored its businesses. */
  ready: boolean
  running: boolean
  scored: boolean
  store: SelectionStore
  quick: QuickFilter[]
  /** Changes whenever the stream says rows changed. */
  rowsCue?: number
  onRows?: (rows: Lead[]) => void
  /** Shared with the map beside the table: the row under the pointer and the pin under it. */
  hover?: HoverStore
  /** Opened from outside (the header's Send button). */
  sendRequest?: number
  nextSearchHref?: string
  emptySays: string
  emptyAction?: React.ReactNode
  label: string
  tableKind: 'search' | 'leads'
}

const DEFAULT_COLUMNS: Record<'search' | 'leads', ColumnId[]> = {
  search: ['email', 'phone', 'website', 'place', 'score'],
  leads: ['email', 'phone', 'website', 'place', 'score', 'found'],
}

const EXTRA_FILTERS: { label: string; patch: LeadFilter }[] = [
  { label: 'Shared inbox emails', patch: { email_kind: 'generic' } },
  { label: 'Personal emails', patch: { email_kind: 'personal' } },
  { label: 'Found on the website', patch: { source: 'site_crawl' } },
  { label: 'Catch-all emails', patch: { verification: 'catch_all' } },
  { label: 'Website could not be read', patch: { crawl_status: 'blocked' } },
]

function chipText(key: string, value: unknown): string {
  if (key === 'email_kind') return value === 'personal' ? 'Personal emails' : 'Shared inbox emails'
  if (key === 'source') return `From ${sourceName(String(value)).toLowerCase()}`
  if (key === 'verification') return `Email check: ${String(value).replace('_', '-')}`
  if (key === 'crawl_status') return `Website: ${value}`
  if (key === 'locality') return `In ${value}`
  if (key === 'category') return `Category: ${String(value).replace(/_/g, ' ')}`
  if (key === 'min_score') return `Score from ${value}`
  if (key === 'max_score') return `Score up to ${value}`
  return `${key.replace(/_/g, ' ')}: ${value}`
}

/** What can be done with the ticked rows. It follows the selection itself, so the panel does not. */
function BulkBar({ store, total, onSend, onLeaveOut }: { store: SelectionStore; total: number | null; onSend: () => void; onLeaveOut: () => void }) {
  const selection = useSyncExternalStore(store.subscribe, store.get, () => NOTHING)
  if (isEmpty(selection)) return null
  const chosen = selectedCount(selection, total)
  return (
    <div role="region" aria-label="Selected businesses" className="pointer-events-none fixed inset-x-0 bottom-6 z-30 flex justify-center px-4 max-sm:bottom-[calc(4.5rem+env(safe-area-inset-bottom))]">
      <div className="pointer-events-auto flex items-center gap-1 rounded-full border border-line bg-paper-raised py-1.5 pl-4 pr-1.5 shadow-float-1" data-testid="bulk-bar">
        <span className="tabular pr-2 font-mono text-xs uppercase tracking-[0.08em] text-ink">{chosen === null ? 'All selected' : `${count(chosen)} selected`}</span>
        <Button size="sm" onClick={onSend}>Send</Button>
        <Button size="sm" variant="ghost" onClick={onLeaveOut}>Leave out</Button>
        <Button size="sm" variant="ghost" onClick={() => store.set(NOTHING)}>Clear</Button>
      </div>
    </div>
  )
}

/**
 * Toolbar, table, bulk bar, lead sheet and send dialog: the same in a search and on /app/leads.
 * Memoised: the page around it re-renders several times a second while a search runs.
 */
export const LeadsPanel = memo(function LeadsPanel(props: LeadsPanelProps) {
  const { searchId, store, ready, running, quick, rowsCue = 0, onRows, tableKind } = props
  const orgId = useOrgId()
  const queryClient = useQueryClient()
  const toasts = useToastManager()
  const { view, key, setView, leadId, openLead, closeLead } = useLeadsView()

  const initial = props.initial && props.initial.viewKey === key ? props.initial.page : undefined
  const leads = useLeads(searchId, view, { enabled: ready, initial })
  const totalQuery = useLeadsTotal(searchId, view, ready)
  const total = totalQuery.data ?? null
  const merged = useMemo(() => mergePages(leads.data?.pages ?? []), [leads.data])
  const rows = merged.rows

  useEffect(() => {
    onRows?.(rows)
  }, [rows, onRows])

  // The text filter is typed freely and reaches the address (and the API) once it settles.
  const [typed, setTyped] = useState(view.filter.q ?? '')
  const settled = useDebounced(typed, 300)
  // The rows on screen answer the previous filter, sort or text until the next answer lands.
  const updating = ready && (leads.isPlaceholderData || typed !== settled)
  const viewRef = useRef(view)
  useEffect(() => {
    viewRef.current = view
  }, [view])
  useEffect(() => {
    const current = viewRef.current
    const q = settled.trim()
    if ((current.filter.q ?? '') !== q) setView({ ...current, filter: { ...current.filter, q: q || undefined } })
  }, [settled, setView])

  // A changed filter is a different set of businesses: the selection does not carry over.
  const filterKey = viewKey({ filter: view.filter, sort: null })
  const lastFilter = useRef(filterKey)
  useEffect(() => {
    if (lastFilter.current === filterKey) return
    lastFilter.current = filterKey
    if (!isEmpty(store.get())) {
      store.set(NOTHING)
      toasts.add({ title: 'The selection was cleared because the filter changed.' })
    }
  }, [filterKey, store, toasts])

  // While the search runs, rows are re-read when the stream says they changed: at most every
  // 3 seconds, and never under someone who has scrolled or ticked something.
  const [scrolled, setScrolled] = useState(false)
  const [shownCue, setShownCue] = useState(0)
  const selectionEmpty = useSyncExternalStore(store.subscribe, () => isEmpty(store.get()), () => true)
  const held = scrolled || !selectionEmpty
  const moreFound = held && rowsCue > shownCue
  const lastRefetch = useRef(0)
  const refetch = leads.refetch
  const refetchTotal = totalQuery.refetch
  const showLatest = useCallback(
    (cue: number) => {
      lastRefetch.current = Date.now()
      setShownCue(cue)
      void refetch()
      void refetchTotal()
    },
    [refetch, refetchTotal],
  )
  useEffect(() => {
    if (!ready || held || rowsCue <= shownCue) return
    const timer = window.setTimeout(() => showLatest(rowsCue), Math.max(0, 3000 - (Date.now() - lastRefetch.current)))
    return () => window.clearTimeout(timer)
  }, [rowsCue, shownCue, ready, held, showLatest])

  const [density, setDensity] = useStoredPreference('pk.density')
  const [storedColumns, setStoredColumns] = useStoredPreference(`pk.columns.${tableKind}`)
  const chosenColumns = useMemo(() => {
    const ids = storedColumns ? (storedColumns.split(',').filter(Boolean) as ColumnId[]) : DEFAULT_COLUMNS[tableKind]
    return props.scored ? ids : ids.filter((id) => id !== 'score')
  }, [storedColumns, tableKind, props.scored])

  const scopeFilter = useMemo<LeadFilter>(() => (searchId ? { ...view.filter, search_id: searchId } : view.filter), [view.filter, searchId])

  const [send, setSend] = useState<SendTarget | null>(null)
  function sendSelection() {
    const current = store.get()
    // Nothing ticked means "all of them" for the next step. A whole search goes by its id, which the
    // API writes best first and refuses while the search is still running; a narrowed one goes as its filter.
    const everything: ExportSelection = searchId && !view.filter.list_id && activeFilterCount(view.filter) === 0 ? { search_id: searchId } : { filter: scopeFilter }
    setSend(isEmpty(current) ? { selection: everything, count: total } : { selection: toApiSelection(current, scopeFilter), count: selectedCount(current, total) })
  }
  // The header's Send button asks by bumping a number; answer each bump once.
  const [answered, setAnswered] = useState(props.sendRequest ?? 0)
  if ((props.sendRequest ?? 0) !== answered) {
    setAnswered(props.sendRequest ?? 0)
    sendSelection()
  }

  const [leaveOut, setLeaveOut] = useState<{ selection: LeadSelection; count: number | null; gone: (id: string) => boolean } | null>(null)
  const leaving = useRef(false)
  async function confirmLeaveOut() {
    if (!leaveOut || leaving.current) return
    leaving.current = true
    const queryKey = leadsKey(orgId, searchId, view)
    const before = queryClient.getQueryData<InfiniteData<LeadsPage, string | null>>(queryKey)
    // The rows leave at once; if the server refuses they come back and the toast says why.
    if (before) queryClient.setQueryData(queryKey, { ...before, pages: withoutRows(before.pages, leaveOut.gone) })
    store.set(NOTHING)
    if (leadId && leaveOut.gone(leadId)) closeLead()
    try {
      const result = await bulkLeads({ action: 'suppress', selection: leaveOut.selection, reason: 'Left out from a search' }, crypto.randomUUID())
      toasts.add({ title: `${businesses(result.affected)} left out.`, type: 'success' })
      void queryClient.invalidateQueries({ queryKey: ['leads', orgId] })
      void queryClient.invalidateQueries({ queryKey: ['leads-total', orgId] })
    } catch (error) {
      if (before) queryClient.setQueryData(queryKey, before)
      toasts.add({ title: 'Nothing was left out.', description: error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE, type: 'error' })
    } finally {
      leaving.current = false
      setLeaveOut(null)
    }
  }

  const filterInput = useRef<HTMLDivElement>(null)
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      const target = event.target
      const typing = target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))
      if (event.key === '/' && !typing && !event.metaKey && !event.ctrlKey) {
        event.preventDefault()
        filterInput.current?.querySelector('input')?.focus()
      } else if (event.key === 'Escape' && !typing && !leadId && !isEmpty(store.get())) store.set(NOTHING)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [leadId, store])

  const setFilter = (patch: LeadFilter) => setView({ ...view, filter: { ...view.filter, ...patch } })
  const extras = Object.entries(view.filter).filter(([name]) => !['q', 'search_id', 'list_id', ...quick.map((item) => item.key)].includes(name))
  const filtered = Object.keys(view.filter).some((name) => name !== 'search_id' && name !== 'list_id')
  const error = leads.error
  const empty = ready && leads.isSuccess && rows.length === 0 && !leads.isPlaceholderData

  return (
    <div className={cn('min-w-0', PILLS)}>
      <div className="flex flex-wrap items-center gap-2 px-4 pb-3 sm:px-6">
        <div ref={filterInput} className="w-full sm:w-64">
          <Input aria-label="Filter by name or website" placeholder="Filter by name or website" value={typed} onChange={(event) => setTyped(event.target.value)} leftIcon={<MagnifyingGlass aria-hidden="true" />} inputClassName="max-sm:text-base" />
        </div>
        {quick.map((item) => {
          const on = view.filter[item.key] === true
          const Mark = QUICK_ICON[item.key]
          return (
            <Button key={item.key} variant="outline" size="sm" aria-pressed={on} onClick={() => setFilter({ [item.key]: on ? undefined : true })} className={cn(on && 'border-ink bg-ink text-paper hover:border-ink hover:bg-ink hover:text-paper')}>
              <Mark aria-hidden="true" />
              {item.label}
              {item.count !== undefined && item.count !== null ? <span className={cn('tabular font-mono text-[11px]', on ? 'text-paper' : 'text-ink-2')}>{count(item.count)}</span> : null}
            </Button>
          )
        })}
        {extras.map(([name, value]) => (
          <Badge key={name} variant="outline" radius="pill" size="md" onRemove={() => setFilter({ [name]: undefined })} removeLabel={`Remove filter: ${chipText(name, value)}`}>
            {chipText(name, value)}
          </Badge>
        ))}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="sm">
              <FunnelSimple aria-hidden="true" />
              Add filter
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-60">
            {EXTRA_FILTERS.map((item) => (
              <DropdownMenuItem key={item.label} onClick={() => setFilter(item.patch)}>
                {item.label}
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <span className="flex-1" />
        <span className="tabular font-mono text-[0.6875rem] uppercase tracking-[0.08em] text-ink-2" role="status" data-testid="leads-total">
          {countLine({ updating, counting: ready && totalQuery.isFetching, total }, businesses)}
        </span>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => setDensity(density === 'compact' ? 'comfortable' : 'compact')}
          aria-label={density === 'compact' ? 'Use roomier rows' : 'Use compact rows'}
          aria-pressed={density === 'compact'}
          title="Row height"
          className="max-sm:hidden"
        >
          <SlidersHorizontal aria-hidden="true" />
        </Button>
        <Popover>
          <PopoverTrigger asChild>
            <Button variant="ghost" size="sm" className="max-sm:hidden">
              <Columns aria-hidden="true" />
              Columns
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" width="sm" className="space-y-2">
            {COLUMNS.filter((column) => props.scored || column.id !== 'score').map((column) => (
              <Checkbox
                key={column.id}
                checkboxSize="sm"
                label={column.label}
                checked={chosenColumns.includes(column.id)}
                onCheckedChange={(checked) => setStoredColumns(COLUMNS.map((item) => item.id).filter((id) => (id === column.id ? checked : chosenColumns.includes(id))).join(','))}
              />
            ))}
            <Button variant="link" size="sm" onClick={() => setStoredColumns(DEFAULT_COLUMNS[tableKind].join(','))} className="-ml-2">
              Reset to default
            </Button>
          </PopoverContent>
        </Popover>
        {props.toolbarEnd}
      </div>

      {running && ready ? (
        <p className="type-table flex flex-wrap items-center gap-x-2 px-4 pb-2 text-ink-2 sm:px-6" role="status">
          Still searching. More businesses may appear.
          {moreFound ? (
            <Button
              variant="link"
              size="sm"
              className="h-auto p-0 text-ink"
              onClick={() => showLatest(rowsCue)}
            >
              The list has changed. Show
            </Button>
          ) : null}
        </p>
      ) : null}

      {error && rows.length === 0 ? (
        <div className="px-4 sm:px-6">
          <LoadError
            message="The businesses could not be loaded."
            requestId={error instanceof ApiError ? error.requestId : null}
            action={<Button variant="outline" onClick={() => leads.refetch()}>Try again</Button>}
          />
        </div>
      ) : empty ? (
        <div className="px-4 sm:px-6">
          {filtered ? (
            <Empty says="Nothing matches these filters." action={<Button variant="outline" onClick={() => { setTyped(''); setView({ filter: {}, sort: view.sort }) }}>Clear filters</Button>} />
          ) : (
            <Empty says={props.emptySays} action={props.emptyAction} />
          )}
        </div>
      ) : !ready ? null : (
        <LeadsTable
          rows={rows}
          hasMore={leads.hasNextPage}
          loadingMore={leads.isFetchingNextPage}
          onLoadMore={leads.fetchNextPage}
          loading={leads.isPending}
          stale={updating}
          store={store}
          total={total}
          sort={view.sort}
          onSort={(sortKey) => setView({ ...view, sort: nextSort(view.sort, sortKey) })}
          running={running}
          columns={chosenColumns}
          density={(density === 'compact' ? 'compact' : 'comfortable') as Density}
          openId={leadId}
          hover={props.hover}
          onOpen={openLead}
          onScrolled={setScrolled}
          label={props.label}
        />
      )}

      <BulkBar
        store={store}
        total={total}
        onSend={sendSelection}
        onLeaveOut={() => {
          const current = store.get()
          setLeaveOut({ selection: toApiSelection(current, scopeFilter), count: selectedCount(current, total), gone: (id) => isSelected(current, id) })
        }}
      />

      <LeadSheet
        leadId={leadId}
        rows={rows}
        onStep={(id) => openLead(id)}
        onClose={closeLead}
        onSend={(lead) => setSend({ selection: { ids: [lead.id] }, count: 1 })}
        onLeaveOut={(lead) => setLeaveOut({ selection: { ids: [lead.id] }, count: 1, gone: (id) => id === lead.id })}
      />
      <SendDialog target={send} onClose={() => setSend(null)} nextSearchHref={props.nextSearchHref} />
      <DialogConfirmation
        open={leaveOut !== null}
        onOpenChange={(open) => !open && setLeaveOut(null)}
        title={`Leave out ${leaveOut?.count === 1 ? 'this business' : leaveOut?.count ? `these ${count(leaveOut.count)} businesses` : 'these businesses'} from now on?`}
        description="They will not appear in future searches, downloads or sends. Only an admin can bring them back, from the suppression list."
        confirmLabel="Leave out"
        onConfirm={confirmLeaveOut}
      />
    </div>
  )
})
