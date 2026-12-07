'use client'

/* The leads table, on the Wensity table. Only the rows near the viewport are in the document (a
   spacer row above and below stands in for the rest), so it scrolls the same at 50 rows and at
   5,000; the next cursor page is fetched as the end comes near. It scrolls with the page. */

import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { useVirtualizer } from '@tanstack/react-virtual'
import { CalendarBlank, EnvelopeSimple, Globe, MapPin, Phone, Stack, Storefront, Target, type Icon } from '@phosphor-icons/react'
import { PixelGrid, type Mark } from '@/components/settings/look'
import { dimmed, RefreshBar } from '@/components/shell/pending'
import { Button } from '@/components/wensity/button'
import { Checkbox } from '@/components/wensity/checkbox'
import { Progress } from '@/components/wensity/progress'
import { Skeleton } from '@/components/wensity/skeleton'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/wensity/table'
import { count, day, safeHref } from '@/lib/format'
import { bestContact } from '@/lib/leads'
import { EVERYTHING, isSelected, NOTHING, setRange, setSelected, toggleLoaded, type HoverStore, type SelectionStore } from '@/lib/selection'
import type { Lead, LeadSort, LeadSortKey } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { SourceTag, VerificationMark } from './source-tag'

export type Density = 'comfortable' | 'compact'
export type ColumnId = 'email' | 'phone' | 'website' | 'place' | 'score' | 'sources' | 'found'

interface Column {
  id: ColumnId
  label: string
  icon: Icon
  /** A share of the room left after the fixed columns, or a fixed width in px. */
  grow?: number
  fixed?: number
  /** The narrowest the column can be before it is dropped. */
  min: number
  sort?: LeadSortKey
  optional?: boolean
}

/** In the order they are dropped last to first when the table is narrow. */
export const COLUMNS: Column[] = [
  { id: 'email', label: 'Email', icon: EnvelopeSimple, grow: 1.5, min: 230 },
  { id: 'phone', label: 'Phone', icon: Phone, grow: 1.15, min: 220 },
  { id: 'website', label: 'Website', icon: Globe, grow: 0.9, min: 150 },
  { id: 'place', label: 'Place', icon: MapPin, grow: 0.8, min: 130 },
  { id: 'score', label: 'Score', icon: Target, fixed: 96, min: 96, sort: 'score' },
  { id: 'sources', label: 'Sources', icon: Stack, fixed: 84, min: 84, optional: true },
  { id: 'found', label: 'Found', icon: CalendarBlank, fixed: 112, min: 112, sort: 'created_at', optional: true },
]

const SELECT = 52
const BUSINESS_MIN = 210
const BUSINESS_GROW = 1.25
const NARROW = 600
const ROW_HEIGHT: Record<Density | 'stacked', number> = { comfortable: 40, compact: 32, stacked: 64 }

/* The registry table, flat on the sheet: fixed layout, hairline row dividers on the cells, and the
   row a person is on drawn as a 2px flag border with 10px corners over a faint flag tint. */
const SURFACE = cn(
  'overflow-visible rounded-none border-0 bg-transparent shadow-none [box-shadow:none]',
  '[&_table]:table-fixed [&_table]:border-separate [&_table]:border-spacing-0',
)
const ROW = cn(
  'type-table cursor-pointer rounded-[10px] border-0 transition-[background-color,outline-color] duration-200',
  'hover:bg-flag/[0.05] hover:outline hover:outline-2 hover:-outline-offset-2 hover:outline-flag',
)
const CELL = 'h-auto overflow-hidden border-b border-line px-0 py-0 pr-3 text-[0.8125rem]'
const HEAD = 'eyebrow h-9 border-b border-line bg-paper px-0 pr-3 text-ink-3 tracking-[0.12em] [&_button]:uppercase'

export interface LeadsTableProps {
  rows: Lead[]
  hasMore: boolean
  loadingMore: boolean
  onLoadMore: () => void
  /** Nothing to show yet. */
  loading: boolean
  /** Rows of the previous view, shown while the next one loads. */
  stale: boolean
  store: SelectionStore
  total: number | null
  sort: LeadSort | null
  onSort: (key: LeadSortKey) => void
  /** The search is still running: a row with no email may only be waiting for its website. */
  running: boolean
  columns: ColumnId[]
  density: Density
  /** The lead open in the sheet: its row is marked, and hovering marks no other meanwhile. */
  openId: string | null
  /** Shared with the map: the row under the pointer, and the pin under it. */
  hover?: HoverStore
  onOpen: (id: string) => void
  /** The scroll position changed away from the top (rows are not inserted under the cursor). */
  onScrolled?: (scrolled: boolean) => void
  label: string
}

function useRowSelected(store: SelectionStore, id: string) {
  return useSyncExternalStore(store.subscribe, () => isSelected(store.get(), id), () => false)
}

const noStore = () => () => {}

/** Each row asks only "is it me?", so moving the pointer re-renders two rows, not the table. */
function useRowHovered(hover: HoverStore | undefined, id: string) {
  return useSyncExternalStore(hover?.subscribe ?? noStore, () => hover?.get() === id, () => false)
}

function scrollParent(element: HTMLElement | null): HTMLElement | null {
  for (let node = element?.parentElement ?? null; node; node = node.parentElement) {
    const overflow = getComputedStyle(node).overflowY
    if (overflow === 'auto' || overflow === 'scroll') return node
  }
  return null
}

/** Website, phone, email as three squares: ink when found, flag when the email is verified, hollow when missing. */
function Coverage({ lead }: { lead: Lead }) {
  const email = bestContact(lead.emails)
  const verified = email?.best.verification === 'ok'
  const marks: Mark[] = [lead.website ? 'found' : 'missing', lead.phones.length > 0 ? 'found' : 'missing', verified ? 'flag' : email ? 'found' : 'missing']
  const words = `website ${lead.website ? 'found' : 'missing'}, phone ${lead.phones.length > 0 ? 'found' : 'missing'}, email ${verified ? 'verified' : email ? 'found' : 'missing'}`
  return <PixelGrid marks={marks} label={words} className="shrink-0 flex-nowrap" />
}

function EmailCell({ lead, running }: { lead: Lead; running: boolean }) {
  const email = bestContact(lead.emails)
  if (!email) {
    const reading = running && lead.website && !lead.crawl_status
    return <span className="text-ink-3">{reading ? 'reading…' : <span className="sr-only">No email</span>}</span>
  }
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className="truncate text-ink">{email.best.value}</span>
      {email.best.verification === 'ok' ? null : <VerificationMark contact={email.best} />}
      <SourceTag source={email.best.source} verified={email.best.verification === 'ok'} />
      {email.more > 0 ? <span className="tabular shrink-0 font-mono text-[11px] text-ink-3">+{email.more}</span> : null}
    </span>
  )
}

function PhoneCell({ lead }: { lead: Lead }) {
  const phone = bestContact(lead.phones)
  if (!phone) return <span className="sr-only">No phone</span>
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span className="tabular truncate font-mono text-[0.75rem] text-ink">{phone.best.value}</span>
      <SourceTag source={phone.best.source} />
    </span>
  )
}

function cell(column: ColumnId, lead: Lead, running: boolean) {
  switch (column) {
    case 'email':
      return <EmailCell lead={lead} running={running} />
    case 'phone':
      return <PhoneCell lead={lead} />
    case 'website': {
      const href = safeHref(lead.website)
      return href ? (
        <a href={href} target="_blank" rel="noopener noreferrer nofollow" onClick={(event) => event.stopPropagation()} className="truncate text-ink-2 underline decoration-line-strong underline-offset-2 hover:text-ink hover:decoration-ink">
          {lead.domain ?? href}
        </a>
      ) : (
        <span className="sr-only">No website</span>
      )
    }
    case 'place':
      return <span className="truncate text-ink-2">{[lead.locality, lead.region].filter(Boolean).join(', ')}</span>
    case 'score':
      return typeof lead.icp_score !== 'number' ? (
        <span className="sr-only">Not scored</span>
      ) : (
        <span className="flex items-center gap-2">
          <span className="tabular w-6 text-right font-mono text-[0.75rem] text-ink">{lead.icp_score}</span>
          <Progress value={lead.icp_score} size="sm" aria-hidden="true" className="w-8 [&>div]:h-1 [&>div]:bg-line [&>div]:ring-0 [&>div>div]:bg-ink [&>div>div]:shadow-none" />
        </span>
      )
    case 'sources':
      return <span className="tabular font-mono text-[0.75rem] text-ink-2">{lead.sources.length}</span>
    case 'found':
      return <span className="tabular font-mono text-[0.75rem] text-ink-2">{day(lead.created_at)}</span>
  }
}

interface RowProps {
  lead: Lead
  height: number
  columns: ColumnId[]
  stacked: boolean
  running: boolean
  /** Its lead is open in the sheet. */
  open: boolean
  /** Some lead is open: the pointer marks no row until it closes. */
  hoverOff: boolean
  cursor: boolean
  store: SelectionStore
  hover?: HoverStore
  onToggle: (id: string, selected: boolean, range: boolean) => void
  onOpen: (id: string) => void
}

const Row = memo(function Row({ lead, height, columns, stacked, running, open, hoverOff, cursor, store, hover, onToggle, onOpen }: RowProps) {
  const selected = useRowSelected(store, lead.id)
  const hovered = useRowHovered(hover, lead.id)
  const active = open || (hovered && !hoverOff)
  const shift = useRef(false)
  const best = stacked ? (bestContact(lead.emails) ?? bestContact(lead.phones)) : null
  return (
    <TableRow
      selected={selected}
      aria-current={open ? 'true' : undefined}
      data-lead={lead.id}
      data-cursor={cursor ? 'true' : undefined}
      onClick={() => onOpen(lead.id)}
      onMouseEnter={hover ? () => hover.set(lead.id) : undefined}
      className={cn(
        ROW,
        selected && 'bg-flag-wash hover:bg-flag-wash',
        active && 'bg-flag/[0.05] outline outline-2 -outline-offset-2 outline-flag',
        cursor && 'outline outline-2 -outline-offset-2 outline-ink hover:outline-ink',
      )}
      style={{ height }}
    >
      <TableCell
        className={cn(CELL, 'pr-0 text-center')}
        // The whole cell is the target, not only the 15px box.
        onClick={(event) => {
          event.stopPropagation()
          if (event.target === event.currentTarget) onToggle(lead.id, !selected, event.shiftKey)
        }}
        onPointerDown={(event) => (shift.current = event.shiftKey)}
        onKeyDown={(event) => (shift.current = event.shiftKey)}
      >
        <span className="pointer-events-none flex justify-center [&>*]:pointer-events-auto">
          <Checkbox checked={selected} onCheckedChange={(next) => onToggle(lead.id, next, shift.current)} aria-label={`Select ${lead.name}`} checkboxSize="sm" fullWidth={false} tabIndex={-1} />
        </span>
      </TableCell>
      <TableCell className={CELL}>
        <span className="flex min-w-0 items-center gap-3">
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[0.8125rem] font-medium leading-[1.125rem] text-ink">{lead.name}</span>
            {stacked ? (
              <span className="flex min-w-0 items-center gap-1.5 text-ink-2">
                {best ? (
                  <>
                    <span className="truncate">{best.best.value}</span>
                    <SourceTag source={best.best.source} verified={best.best.verification === 'ok'} />
                  </>
                ) : (
                  <span className="text-ink-3">{running && lead.website && !lead.crawl_status ? 'reading…' : 'No email or phone'}</span>
                )}
              </span>
            ) : height >= ROW_HEIGHT.comfortable && lead.category ? (
              <span className="block truncate text-[0.6875rem] leading-[0.875rem] text-ink-3">{lead.category.replace(/_/g, ' ')}</span>
            ) : null}
          </span>
          <Coverage lead={lead} />
        </span>
      </TableCell>
      {columns.map((column) => (
        <TableCell key={column} className={CELL}>
          <span className="flex min-w-0 items-center">{cell(column, lead, running)}</span>
        </TableCell>
      ))}
    </TableRow>
  )
})

/** The header checkbox: it alone follows the whole selection, so the table does not. */
function SelectLoaded({ store, ids }: { store: SelectionStore; ids: readonly string[] }) {
  const selection = useSyncExternalStore(store.subscribe, store.get, () => NOTHING)
  const all = ids.length > 0 && ids.every((id) => isSelected(selection, id))
  const some = !all && ids.some((id) => isSelected(selection, id))
  return (
    <Checkbox
      checked={all ? true : some ? 'indeterminate' : false}
      onCheckedChange={() => store.set((current) => (current.mode === 'filter' ? NOTHING : toggleLoaded(current, ids)))}
      aria-label="Select every business loaded"
      checkboxSize="sm"
      fullWidth={false}
    />
  )
}

/** The lines above the rows that offer, or state, "everything that matches". */
function SelectionNotes({ store, ids, hasMore, total }: { store: SelectionStore; ids: readonly string[]; hasMore: boolean; total: number | null }) {
  const selection = useSyncExternalStore(store.subscribe, store.get, () => NOTHING)
  if (selection.mode === 'filter') {
    return (
      <p className="type-table flex flex-wrap items-center gap-x-2 border-b border-line bg-flag-wash px-3 py-2 text-ink" role="status">
        Everything that matches is selected{total !== null ? `: ${count(Math.max(0, total - selection.excluded.size))} businesses` : ''}.
        <Button variant="link" size="sm" onClick={() => store.set(NOTHING)} className="h-auto p-0 text-flag-text">
          Clear
        </Button>
      </p>
    )
  }
  // Cheapest test first: nothing ticked is the usual case, and needs no walk over the rows.
  if (!hasMore || ids.length === 0 || selection.ids.size < ids.length || !ids.every((id) => selection.ids.has(id))) return null
  return (
    <p className="type-table flex flex-wrap items-center gap-x-2 border-b border-line bg-paper-sunk px-3 py-2 text-ink-2" role="status">
      All {count(ids.length)} loaded so far are selected.
      <Button variant="link" size="sm" onClick={() => store.set(EVERYTHING)} className="h-auto p-0 text-flag-text">
        Select all {total !== null ? count(total) : ''} that match
      </Button>
    </p>
  )
}

/** A row still on its way: the Wensity skeleton across the row. */
function SkeletonRow({ height, span }: { height: number; span: number }) {
  return (
    <TableRow aria-hidden="true" className="border-0 hover:bg-transparent" style={{ height }}>
      <TableCell colSpan={span} className={cn(CELL, 'px-4')}>
        <Skeleton tone="soft" className="h-2.5 w-full max-w-[28rem] rounded-full" />
      </TableCell>
    </TableRow>
  )
}

/** Room for the rows that are not drawn, so the scroll height is the whole list's. */
function Spacer({ height, span }: { height: number; span: number }) {
  if (height <= 0) return null
  return (
    <tr aria-hidden="true" style={{ height }}>
      <td colSpan={span} className="p-0" />
    </tr>
  )
}

/** Column widths in px: the fixed ones as they are, the rest share what is left by their weight. */
function widthsOf(width: number, shown: Column[]): number[] {
  const fixed = shown.reduce((sum, column) => sum + (column.fixed ?? 0), 0)
  const grow = BUSINESS_GROW + shown.reduce((sum, column) => sum + (column.grow ?? 0), 0)
  const free = Math.max(0, width - SELECT - fixed)
  return [SELECT, (free * BUSINESS_GROW) / grow, ...shown.map((column) => column.fixed ?? (free * (column.grow ?? 0)) / grow)]
}

export function LeadsTable(props: LeadsTableProps) {
  const { rows, hasMore, loadingMore, onLoadMore, loading, stale, store, total, sort, onSort, running, density, openId, hover, onOpen, onScrolled, label } = props
  const root = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLTableSectionElement>(null)
  const [scroller, setScroller] = useState<HTMLElement | null>(null)
  const [width, setWidth] = useState(1200)
  const [margin, setMargin] = useState(0)
  const [cursor, setCursor] = useState(-1)
  const lastToggled = useRef<string | null>(null)

  useLayoutEffect(() => {
    const element = scrollParent(root.current)
    setScroller(element)
    if (!element || !root.current || !body.current) return
    const measure = () => {
      if (!root.current || !body.current) return
      setWidth(root.current.clientWidth)
      const next = Math.round(body.current.getBoundingClientRect().top - element.getBoundingClientRect().top + element.scrollTop)
      setMargin((current) => (Math.abs(current - next) > 1 ? next : current))
    }
    measure()
    // Anything above the table changing height (the progress block, a banner) moves it.
    const observer = new ResizeObserver(measure)
    observer.observe(root.current)
    for (const child of Array.from(element.children)) observer.observe(child)
    return () => observer.disconnect()
  }, [])

  const stacked = width < NARROW
  const height = stacked ? ROW_HEIGHT.stacked : ROW_HEIGHT[density]

  // Drop the lowest-priority columns that do not fit; nothing scrolls sideways.
  const columns = useMemo(() => {
    if (stacked) return []
    let room = width - SELECT - BUSINESS_MIN
    const fit: ColumnId[] = []
    for (const column of COLUMNS) {
      if (!props.columns.includes(column.id)) continue
      if (room < column.min) break
      room -= column.min
      fit.push(column.id)
    }
    return fit
  }, [props.columns, stacked, width])
  const shown = COLUMNS.filter((column) => columns.includes(column.id))
  const widths = widthsOf(width, shown)
  const span = shown.length + 2

  const pending = loading ? 12 : hasMore ? 6 : 0
  // TanStack Virtual hands back functions the React Compiler cannot memoise; this component is left uncompiled.
  // eslint-disable-next-line react-hooks/incompatible-library
  const virtualizer = useVirtualizer({
    count: rows.length + pending,
    getScrollElement: () => scroller,
    estimateSize: () => height,
    overscan: 10,
    scrollMargin: margin,
  })
  useEffect(() => virtualizer.measure(), [height, virtualizer])

  const items = virtualizer.getVirtualItems()
  const lastIndex = items.length ? items[items.length - 1].index : 0
  const before = items.length ? items[0].start - margin : 0
  const after = items.length ? virtualizer.getTotalSize() - (items[items.length - 1].end - margin) : 0
  useEffect(() => {
    if (hasMore && !loadingMore && !loading && lastIndex >= rows.length - 40) onLoadMore()
  }, [hasMore, loadingMore, loading, lastIndex, rows.length, onLoadMore])

  useEffect(() => {
    if (!scroller || !onScrolled) return
    let scrolled = false
    const onScroll = () => {
      const next = scroller.scrollTop > margin + 8
      if (next !== scrolled) onScrolled((scrolled = next))
    }
    scroller.addEventListener('scroll', onScroll, { passive: true })
    return () => scroller.removeEventListener('scroll', onScroll)
  }, [scroller, margin, onScrolled])

  const ids = useMemo(() => rows.map((row) => row.id), [rows])
  const idsRef = useRef(ids)
  useEffect(() => {
    idsRef.current = ids
  }, [ids])

  const onToggle = useCallback(
    (id: string, selected: boolean, range: boolean) => {
      const from = lastToggled.current
      store.set((current) => (range && from ? setRange(current, idsRef.current, from, id, selected) : setSelected(current, id, selected)))
      lastToggled.current = id
    },
    [store],
  )

  function onKeyDown(event: React.KeyboardEvent) {
    if (event.target !== event.currentTarget || event.metaKey || event.ctrlKey || event.altKey) return
    const key = event.key.toLowerCase()
    const move = key === 'j' || key === 'arrowdown' ? 1 : key === 'k' || key === 'arrowup' ? -1 : 0
    if (move) {
      event.preventDefault()
      const next = Math.min(rows.length - 1, Math.max(0, cursor + move))
      setCursor(next)
      virtualizer.scrollToIndex(next, { align: 'auto' })
      hover?.set(rows[next]?.id ?? null)
      return
    }
    const row = rows[cursor]
    if (!row) return
    if (key === 'x' || key === ' ') {
      event.preventDefault()
      onToggle(row.id, !isSelected(store.get(), row.id), event.shiftKey)
    } else if (key === 'enter') {
      event.preventDefault()
      onOpen(row.id)
    }
  }

  const direction = (key?: LeadSortKey) => (key && sort === key ? 'asc' : key && sort === `-${key}` ? 'desc' : null)
  const head = (column: { sort?: LeadSortKey; label: string; icon: Icon }) => (
    <TableHead
      sortable={Boolean(column.sort)}
      sortDirection={direction(column.sort)}
      onSort={column.sort ? () => onSort(column.sort!) : undefined}
      className={cn(HEAD, direction(column.sort) && 'text-ink after:hidden [&_svg]:text-flag')}
    >
      <span className="inline-flex items-center gap-1.5">
        <column.icon aria-hidden="true" className="size-3.5 shrink-0" />
        {column.label}
      </span>
    </TableHead>
  )

  return (
    <div ref={root} className="relative min-w-0">
      <SelectionNotes store={store} ids={ids} hasMore={hasMore} total={total} />

      {/* Takes no room, and stays in view with the column headers however far the page has scrolled. */}
      <div className="sticky top-[var(--sticky-top,0px)] z-30 h-0">
        <RefreshBar active={stale} label="Updating the list" />
      </div>

      <Table
        density="compact"
        // The keys: j or k (or the arrows) move, x or space ticks, enter opens.
        aria-label={`${label}. Use j and k to move, x to select, enter to open.`}
        aria-busy={loading || stale}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onMouseLeave={hover ? () => hover.set(null) : undefined}
        data-testid="leads-grid"
        className={cn(SURFACE, 'outline-none focus-visible:shadow-[inset_0_0_0_2px_var(--ink)]')}
      >
        <colgroup>
          {widths.map((value, index) => (
            <col key={index} style={{ width: value }} />
          ))}
        </colgroup>
        <TableHeader className="sticky top-[var(--sticky-top,0px)] z-20 border-0 bg-paper">
          <TableRow className="border-0 hover:bg-transparent">
            <TableHead className={cn(HEAD, 'pr-0 text-center')}>
              <span className="flex justify-center">
                <SelectLoaded store={store} ids={ids} />
              </span>
            </TableHead>
            {head({ sort: 'name', label: 'Business', icon: Storefront })}
            {shown.map((column) => (
              <Fragment key={column.id}>{head(column)}</Fragment>
            ))}
          </TableRow>
        </TableHeader>

        {/* isolate: chips inside the rows carry their own z-index, and must stay under the sticky header. */}
        <TableBody ref={body} className={cn('isolate', dimmed(stale))}>
          <Spacer height={before} span={span} />
          {items.map((item) => {
            const lead = rows[item.index]
            if (!lead) return <SkeletonRow key={`pending-${item.index}`} height={height} span={span} />
            return (
              <Row
                key={lead.id}
                lead={lead}
                height={height}
                columns={columns}
                stacked={stacked}
                running={running}
                open={openId === lead.id}
                hoverOff={openId !== null}
                cursor={cursor === item.index}
                store={store}
                hover={hover}
                onToggle={onToggle}
                onOpen={onOpen}
              />
            )
          })}
          <Spacer height={after} span={span} />
        </TableBody>
      </Table>

      <div className="flex min-h-11 flex-wrap items-center justify-between gap-2 px-4 py-2 text-ink-2">
        <span role="status" className="tabular font-mono text-[0.6875rem] uppercase tracking-[0.08em]">
          {loading ? 'Loading…' : stale ? 'Updating…' : loadingMore ? 'Loading more…' : total !== null && total > rows.length ? `Showing ${count(rows.length)} of ${count(total)}` : `${count(rows.length)} shown`}
        </span>
        {hasMore ? (
          <Button variant="outline" size="sm" loading={loadingMore} onClick={onLoadMore} className="rounded-full">
            Load more
          </Button>
        ) : null}
      </div>
    </div>
  )
}
