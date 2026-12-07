'use client'

import Link from 'next/link'
import { Coins, EnvelopeSimple, MagnifyingGlass, StopCircle, Storefront, WarningCircle, XCircle, type Icon } from '@phosphor-icons/react'
import { LinkButton } from '@/components/shell/link-button'
import { CARD } from '@/components/shell/states'
import { Button } from '@/components/wensity/button'
import { Card, CardContent, CardHeader } from '@/components/wensity/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/wensity/table'
import { useCategoryLabels, useRecentSearches, useSearchHistory } from '@/lib/client/queries/search'
import { useCredits, useSession } from '@/lib/client/queries/session'
import { count, day, dayAgo } from '@/lib/format'
import { categoryIds } from '@/lib/search-draft'
import { isTerminal } from '@/lib/search-events'
import { foundSentence, narrate, searchSentence, told } from '@/lib/search-story'
import type { Page, Search } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { CELL, FIRST, LAST, LIST_BARE, LIST_ROW, LIST_TABLE } from './list-style'
import { Meter, SearchStatusPill, toneOf } from './search-status'
import { StatPanel } from './stat-panel'

const anyRunning = (searches: Search[] | undefined) => (searches ?? []).some((search) => !isTerminal(search.status))

function useTold(search: Search) {
  const unit = useSession().org?.settings.distance_unit ?? 'km'
  return told(search, useCategoryLabels(categoryIds(search.params)), unit)
}

const found = (search: Search) => search.summary?.after_dedupe ?? search.progress.leads
const kept = (search: Search) => search.status === 'done' || search.status === 'partial'

function crawlFraction(search: Search): number | undefined {
  const { crawl_done: done, crawl_total: total } = search.progress
  return typeof done === 'number' && total ? Math.round((done / total) * 100) : undefined
}

/** The share of a finished search's businesses that have an email, when the summary says. */
function emailShare(search: Search): number | undefined {
  const total = found(search)
  const withEmail = search.summary?.with_email
  return kept(search) && typeof withEmail === 'number' && total ? Math.round((withEmail / total) * 100) : undefined
}

/** Running: how far through the websites it is. Finished: how many have an email. */
function SearchMeter({ search, className }: { search: Search; className?: string }) {
  if (!isTerminal(search.status)) return <Meter percent={crawlFraction(search)} label="Websites read" className={className} />
  const share = emailShare(search)
  return share === undefined ? null : <Meter percent={share} label="Businesses with an email" className={className} />
}

const ROW_LINK = 'text-ink outline-none'

function SearchRow({ search }: { search: Search }) {
  const words = useTold(search)
  return (
    <TableRow className={LIST_ROW}>
      <TableCell className={cn(CELL, FIRST)}>
        <Link href={`/app/searches/${search.id}`} className={cn(ROW_LINK, 'text-[15px] font-medium')}>
          {searchSentence(search, words)}
        </Link>
      </TableCell>
      <TableCell className={CELL}>
        <SearchStatusPill search={search} />
        {!isTerminal(search.status) ? <Meter percent={crawlFraction(search)} label="Progress" className="mt-2 w-32" /> : null}
      </TableCell>
      <TableCell className={cn(CELL, 'tabular text-right')}>{typeof found(search) === 'number' ? count(found(search)!) : ''}</TableCell>
      <TableCell className={cn(CELL, 'tabular text-right max-sm:hidden')}>{typeof search.credits.spent === 'number' ? count(search.credits.spent) : ''}</TableCell>
      <TableCell className={cn(CELL, LAST, 'font-mono text-xs tabular text-ink-2 max-sm:hidden')}>{day(search.created_at)}</TableCell>
    </TableRow>
  )
}

/** Every search, newest first. Running searches show their state live, by re-reading the list. */
export function SearchHistory({ initial }: { initial: Page<Search> }) {
  const history = useSearchHistory(initial, anyRunning)
  const searches = history.data.pages.flatMap((page) => page.data)
  return (
    <div className="space-y-4">
      <Card className={cn(CARD, 'px-2 py-2')}>
        <Table density="comfortable" className={cn(LIST_TABLE, LIST_BARE)}>
          <TableHeader>
            <TableRow className="border-b-0 hover:bg-transparent">
              <TableHead className="border-b border-line text-[13px] font-normal text-ink-2">Search</TableHead>
              <TableHead className="border-b border-line text-[13px] font-normal text-ink-2">State</TableHead>
              <TableHead className="border-b border-line text-right text-[13px] font-normal text-ink-2">Businesses</TableHead>
              <TableHead className="border-b border-line text-right text-[13px] font-normal text-ink-2 max-sm:hidden">Credits used</TableHead>
              <TableHead className="border-b border-line text-[13px] font-normal text-ink-2 max-sm:hidden">Started</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {searches.map((search) => (
              <SearchRow key={search.id} search={search} />
            ))}
          </TableBody>
        </Table>
      </Card>
      {history.hasNextPage ? (
        <Button variant="outline" loading={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()} className="rounded-full">
          {history.isFetchingNextPage ? 'Loading older searches' : 'Show older searches'}
        </Button>
      ) : null}
      {history.isFetchNextPageError ? <p role="alert" className="text-ink-2">Older searches could not be loaded. Try again.</p> : null}
    </div>
  )
}

/** Four numbers from what Home already holds (the recent searches and the balance), joined in one panel. */
function Stats({ searches, limit }: { searches: Search[]; limit: number }) {
  const credits = useCredits()
  const now = new Date()
  const thisMonth = searches.filter((search) => {
    const at = new Date(search.created_at)
    return at.getFullYear() === now.getFullYear() && at.getMonth() === now.getMonth()
  }).length
  // Only the latest few are loaded: if every one of them is from this month, there may be more.
  const more = thisMonth === searches.length && searches.length >= limit
  const finished = searches.filter(kept)
  const businesses = finished.reduce((sum, search) => sum + (found(search) ?? 0), 0)
  const summed = finished.filter((search) => typeof search.summary?.with_email === 'number' && found(search))
  const emailTotal = summed.reduce((sum, search) => sum + (found(search) ?? 0), 0)
  const withEmail = summed.reduce((sum, search) => sum + (search.summary?.with_email ?? 0), 0)

  return (
    <StatPanel
      label="At a glance"
      stats={[
        { label: 'Searches', icon: MagnifyingGlass, value: thisMonth, unit: more ? '+' : undefined, caption: 'this month' },
        { label: 'Businesses found', icon: Storefront, value: businesses, caption: `in your last ${count(searches.length)} searches` },
        { label: 'Have an email', icon: EnvelopeSimple, value: emailTotal ? Math.round((withEmail / emailTotal) * 100) : null, unit: '%', caption: emailTotal ? `${count(withEmail)} of ${count(emailTotal)}` : 'none finished yet', flag: true },
        ...(credits ? [{ label: 'Credits', icon: Coins, value: credits.balance, caption: 'left to spend' }] : []),
      ]}
    />
  )
}

function Continue({ search }: { search: Search }) {
  const words = useTold(search)
  const running = !isTerminal(search.status)
  const says = running
    ? narrate(search.status, search.progress, words)
    : kept(search)
      ? `${foundSentence(words, { leads: found(search) ?? 0, with_email: search.summary?.with_email ?? null, with_phone: null })} Found ${dayAgo(search.created_at)}.`
      : narrate(search.status, search.progress, words)
  const href = `/app/searches/${search.id}`
  return (
    <Card role="region" aria-label="Continue" className={cn(CARD, 'shadow-float-1 dark:shadow-none')}>
      <CardHeader className="flex-row items-center justify-between gap-3 space-y-0 px-6 pb-0 pt-5">
        <p className="text-[13px] text-ink-2">
          Latest search <span className="text-ink-3">· {dayAgo(search.created_at)}</span>
        </p>
        <SearchStatusPill search={search} />
      </CardHeader>
      <CardContent className="space-y-5 px-6 pb-6 pt-4">
        <p className="say max-w-[36ch] text-ink">{says}</p>
        <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
          <LinkButton href={href}>{running ? 'Watch progress' : kept(search) && (found(search) ?? 0) > 0 ? 'Review and send' : 'Open the search'}</LinkButton>
          <SearchMeter search={search} className="w-full max-w-[240px]" />
        </div>
      </CardContent>
    </Card>
  )
}

const ICON: Record<ReturnType<typeof toneOf>, Icon> = { running: MagnifyingGlass, muted: Storefront, caution: WarningCircle, danger: XCircle }
const ICON_TONE: Record<ReturnType<typeof toneOf>, string> = { running: 'text-flag', muted: 'text-ink-2', caution: 'text-caution', danger: 'text-danger' }

function RecentRow({ search }: { search: Search }) {
  const words = useTold(search)
  const total = found(search)
  const tone = toneOf(search)
  const Glyph = search.status === 'cancelled' ? StopCircle : ICON[tone]
  const sub = [!isTerminal(search.status) ? (typeof total === 'number' ? `${count(total)} so far` : 'Starting') : typeof total === 'number' ? `${count(total)} businesses` : null, day(search.created_at)].filter(Boolean)
  return (
    <TableRow className={LIST_ROW}>
      <TableCell className={cn(CELL, FIRST, 'w-10 pr-0')}>
        <Glyph aria-hidden="true" className={cn('size-5', ICON_TONE[tone])} />
      </TableCell>
      <TableCell className={cn(CELL, 'max-w-0 py-3')}>
        <Link href={`/app/searches/${search.id}`} className={cn(ROW_LINK, 'block truncate text-[15px] font-medium')}>
          {searchSentence(search, words)}
        </Link>
        <span className="mt-0.5 block text-[13px] text-ink-2">{sub.join(' · ')}</span>
      </TableCell>
      <TableCell className={cn(CELL, 'w-56 max-sm:hidden')}>
        <SearchMeter search={search} />
      </TableCell>
      <TableCell className={cn(CELL, LAST, 'w-px text-right')}>
        <SearchStatusPill search={search} />
      </TableCell>
    </TableRow>
  )
}

const HOME_LIMIT = 6

/** Home: the numbers, the latest search and the ones before it. */
export function HomeBlocks({ initial }: { initial: Search[] }) {
  const searches = useRecentSearches(HOME_LIMIT, initial, anyRunning)
  const all = searches.data ?? []
  const [latest, ...rest] = all
  if (!latest) return null
  const shown = rest.slice(0, 5)
  return (
    <div className="space-y-6">
      <Stats searches={all} limit={HOME_LIMIT} />
      <Continue search={latest} />
      {shown.length > 0 ? (
        <section aria-labelledby="recent-title">
          <div className="flex items-baseline justify-between gap-3 border-b border-line pb-3">
            <h2 id="recent-title" className="text-[15px] font-medium text-ink">
              Before that
            </h2>
            <p className="font-mono text-xs text-ink-2">
              {count(shown.length)} of {count(rest.length)}
              {rest.length >= HOME_LIMIT - 1 ? '+' : ''} ·{' '}
              <Link href="/app/searches" className="underline decoration-line-strong underline-offset-4 transition-colors duration-[var(--dur-move)] hover:text-ink hover:decoration-flag">
                all searches
              </Link>
            </p>
          </div>
          <Table density="comfortable" className={cn(LIST_TABLE, LIST_BARE, 'mt-1')}>
            <TableHeader className="sr-only">
              <TableRow>
                <TableHead>State</TableHead>
                <TableHead>Search</TableHead>
                <TableHead className="max-sm:hidden">Progress</TableHead>
                <TableHead>Status</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {shown.map((search) => (
                <RecentRow key={search.id} search={search} />
              ))}
            </TableBody>
          </Table>
        </section>
      ) : null}
    </div>
  )
}
