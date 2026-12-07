'use client'

import { memo, useCallback, useState } from 'react'
import { IconChevronLeft, IconChevronRight, IconDownload, IconMail, IconPhone, IconSearchOff, IconWorld } from '@tabler/icons-react'
import { Button } from '@/components/wensity/button'
import { EmptyState, EmptyStateIllustration } from '@/components/wensity/empty-state'
import { Select } from '@/components/wensity/select'
import { Skeleton } from '@/components/wensity/skeleton'
import { Slider } from '@/components/wensity/slider'
import { ApiError, type Contact, type Job, type Lead, type LeadFilters, type LeadPage } from '@/lib/app/api'
import { count, host, provenance } from '@/lib/app/format'
import { useResource } from '@/lib/app/use-resource'
import { cn } from '@/lib/utils'
import { ErrorPanel, Panel, ProvenanceMark } from './bits'
import { LeadDrawer } from './lead-drawer'
import { useApp } from './session'

const PAGE_SIZES = [50, 100, 250, 1000]
const SIZE_OPTIONS = PAGE_SIZES.map((size) => ({ value: String(size), label: `${count(size)} rows` }))

function FilterChip({ pressed, onPressedChange, children }: { pressed: boolean; onPressedChange: (pressed: boolean) => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={() => onPressedChange(!pressed)}
      className={cn(
        'inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border px-2.5 text-[13px] transition-colors',
        pressed ? 'border-primary bg-primary/10 font-medium text-primary-text' : 'border-line text-text-1 hover:bg-surface-2 hover:text-text-0',
      )}
    >
      <span
        aria-hidden="true"
        className={cn('grid size-3.5 place-items-center rounded-[3px] border', pressed ? 'border-primary bg-primary' : 'border-[var(--border-strong)]')}
      >
        {pressed ? (
          <svg viewBox="0 0 12 12" className="size-2.5 text-primary-foreground">
            <path d="M2.5 6.2 5 8.6l4.5-5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        ) : null}
      </span>
      {children}
    </button>
  )
}

function Contacts({ contacts, isEmail, empty }: { contacts: Contact[]; isEmail: boolean; empty: string }) {
  if (!contacts.length) return <span className="text-text-2">{empty}</span>
  const shown = contacts.slice(0, 2)
  return (
    <div className="space-y-1">
      {shown.map((contact) => (
        <div key={contact.value} className="flex min-w-0 items-center gap-1.5">
          <span className="readout min-w-0 truncate text-[12.5px] text-text-0" title={contact.value}>
            {contact.value}
          </span>
          {isEmail && contact.kind && contact.kind !== 'generic' ? <span className="shrink-0 text-[11px] text-text-1">{contact.kind}</span> : null}
          {isEmail && contact.verification === 'ok' ? <span className="shrink-0 text-[11px] text-success">verified</span> : null}
          <ProvenanceMark kind={provenance(contact)} />
        </div>
      ))}
      {contacts.length > shown.length ? <p className="text-[11.5px] text-text-1">+ {contacts.length - shown.length} more</p> : null}
    </div>
  )
}

function Score({ lead, threshold }: { lead: Lead; threshold: number }) {
  if (lead.icp_score === null || lead.icp_score === undefined) {
    return (
      <span className="text-text-2" title="Not scored: the website could not be read">
        n/a
      </span>
    )
  }
  return (
    <span
      className={cn(
        'readout inline-flex h-6 min-w-9 items-center justify-center rounded-md border px-1.5 text-[12.5px] font-medium',
        lead.icp_score >= threshold ? 'border-strike/70 bg-strike/25 text-text-0' : 'border-line text-text-1',
      )}
    >
      {lead.icp_score}
    </span>
  )
}

const CELL = 'block px-3.5 md:table-cell md:px-3 md:py-2.5 md:align-top'

interface RowProps {
  lead: Lead
  selected: boolean
  showScore: boolean
  threshold: number
  onOpen: (lead: Lead) => void
}

const LeadRow = memo(function LeadRow({ lead, selected, showScore, threshold, onOpen }: RowProps) {
  const place = [lead.locality, lead.region].filter(Boolean).join(', ')
  return (
    <tr
      onClick={() => onOpen(lead)}
      data-testid="lead-row"
      className={cn(
        'block cursor-pointer border-b border-line-soft py-3 text-[13px] transition-colors last:border-b-0 hover:bg-surface-1 md:table-row md:py-0',
        selected && 'bg-surface-2 hover:bg-surface-2',
      )}
    >
      <td className={cn(CELL, 'md:pl-4')}>
        <div className="flex items-start justify-between gap-3">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation()
              onOpen(lead)
            }}
            className="min-w-0 cursor-pointer rounded-sm text-left text-sm font-medium text-text-0 underline-offset-4 hover:underline md:truncate"
          >
            {lead.name}
          </button>
          {showScore ? (
            <span className="shrink-0 md:hidden">
              <Score lead={lead} threshold={threshold} />
            </span>
          ) : null}
        </div>
        <p className="mt-0.5 truncate text-[12px] text-text-1">
          <span className="readout md:hidden">{lead.category}</span>
          {lead.category && place ? <span className="md:hidden">, </span> : null}
          {place || <span className="max-md:hidden">no locality listed</span>}
        </p>
      </td>
      <td className={cn(CELL, 'hidden')}>
        <span className="readout block truncate text-[12px] text-text-1" title={lead.category ?? undefined}>
          {lead.category ?? ''}
        </span>
      </td>
      <td className={cn(CELL, 'max-md:mt-2 max-md:flex max-md:items-start max-md:gap-2')}>
        <IconWorld aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-text-2 md:hidden" stroke={1.7} />
        {lead.website ? (
          <div className="min-w-0">
            <a
              href={lead.website}
              target="_blank"
              rel="noreferrer noopener"
              onClick={(event) => event.stopPropagation()}
              className="readout block truncate rounded-sm text-[12.5px] text-primary-text underline-offset-4 hover:underline"
            >
              {lead.domain ?? host(lead.website)}
            </a>
            {lead.crawl_status && lead.crawl_status !== 'ok' ? (
              <span className="text-[11.5px] text-text-1">
                {lead.crawl_status === 'robots' ? 'not read (robots.txt)' : lead.crawl_status === 'blocked' ? 'blocked the crawler' : 'could not be read'}
              </span>
            ) : null}
          </div>
        ) : (
          <span className="text-text-2">no website</span>
        )}
      </td>
      <td className={cn(CELL, 'max-md:mt-1.5 max-md:flex max-md:items-start max-md:gap-2')}>
        <IconPhone aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-text-2 md:hidden" stroke={1.7} />
        <div className="min-w-0 flex-1">
          <Contacts contacts={lead.phones} isEmail={false} empty="no phone" />
        </div>
      </td>
      <td className={cn(CELL, 'max-md:mt-1.5 max-md:flex max-md:items-start max-md:gap-2', !showScore && 'md:pr-4')}>
        <IconMail aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-text-2 md:hidden" stroke={1.7} />
        <div className="min-w-0 flex-1">
          <Contacts contacts={lead.emails} isEmail empty="no email" />
        </div>
      </td>
      {showScore ? (
        <td className={cn(CELL, 'hidden md:pr-4 md:text-right')}>
          <Score lead={lead} threshold={threshold} />
        </td>
      ) : null}
    </tr>
  )
})

const TH = 'sticky top-14 z-10 border-b border-line bg-surface-1 px-3 py-2 text-left text-[12px] font-medium text-text-1 max-lg:static'

function filterKey(filters: LeadFilters): string {
  return JSON.stringify(filters)
}

export function Results({ job }: { job: Job }) {
  const { api } = useApp()
  const summary = job.summary
  const scoredSearch = Boolean(job.params.icp) || (summary?.scored ?? 0) > 0
  const verifiedSearch = Boolean(job.params.verify || job.params.only_verified)
  const threshold = job.params.score_threshold ?? 60

  const [filters, setFilters] = useState<LeadFilters>({})
  const [scoreDraft, setScoreDraft] = useState(0)
  const [offset, setOffset] = useState(0)
  const [pageSize, setPageSize] = useState(100)
  const [selected, setSelected] = useState<Lead | null>(null)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [download, setDownload] = useState<{ busy: boolean; error: ApiError | null }>({ busy: false, error: null })

  const key = `${job.id}|${filterKey(filters)}|${offset}|${pageSize}`
  const page = useResource<LeadPage>(key, (signal) => api.leads(job.id, filters, offset, pageSize, signal))
  const shown = page.data ?? page.previous
  const filtered = Object.keys(filters).length > 0

  const openLead = useCallback((lead: Lead) => {
    setSelected(lead)
    setDrawerOpen(true)
  }, [])

  function toggle(name: 'has_email' | 'has_phone' | 'has_website' | 'verified', on: boolean) {
    setOffset(0)
    setFilters((current) => {
      const next = { ...current }
      if (on) next[name] = true
      else delete next[name]
      return next
    })
  }

  function commitScore(value: number) {
    setOffset(0)
    setFilters((current) => {
      const next = { ...current }
      if (value > 0) next.min_score = value
      else delete next.min_score
      return next
    })
  }

  function clearFilters() {
    setOffset(0)
    setScoreDraft(0)
    setFilters({})
  }

  async function downloadCsv() {
    setDownload({ busy: true, error: null })
    try {
      await api.downloadCsv(job.id, filters)
      setDownload({ busy: false, error: null })
    } catch (caught) {
      setDownload({ busy: false, error: caught instanceof ApiError ? caught : new ApiError(0, 'The download did not start.') })
    }
  }

  const total = shown?.total ?? 0
  const first = total === 0 ? 0 : (shown?.offset ?? 0) + 1
  const last = Math.min(total, (shown?.offset ?? 0) + (shown?.leads.length ?? 0))
  const unfilteredTotal = summary?.after_dedupe ?? total

  return (
    <section aria-labelledby="results-title" className="mt-8">
      <div className="flex flex-wrap items-end justify-between gap-3 pb-3">
        <div>
          <h2 id="results-title" className="heading text-xl font-semibold text-text-0">
            Leads
          </h2>
          <p className="mt-0.5 text-[13px] text-text-1" aria-live="polite" data-testid="lead-count">
            {shown && !page.loading
              ? filtered
                ? `${count(total)} of ${count(unfilteredTotal)} match the filters`
                : `${count(total)} ${total === 1 ? 'lead' : 'leads'}, ${scoredSearch ? 'best score first' : 'most reliable first'}`
              : shown
                ? 'Updating the list'
                : 'Loading leads'}
          </p>
        </div>
        <Button variant="outline" size="md" onClick={downloadCsv} loading={download.busy} disabled={unfilteredTotal === 0 || page.loading} leftIcon={<IconDownload />}>
          {filtered && !page.loading ? `Download ${count(total)} as CSV` : 'Download CSV'}
        </Button>
      </div>

      {download.error ? <ErrorPanel error={download.error} title="The CSV could not be downloaded" onRetry={downloadCsv} className="mb-3" /> : null}

      <Panel className="overflow-clip">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3 border-b border-line bg-surface-1 px-3.5 py-2.5 md:px-4">
          <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Filter leads">
            <FilterChip pressed={filters.has_email === true} onPressedChange={(on) => toggle('has_email', on)}>
              Has email
            </FilterChip>
            <FilterChip pressed={filters.has_phone === true} onPressedChange={(on) => toggle('has_phone', on)}>
              Has phone
            </FilterChip>
            <FilterChip pressed={filters.has_website === true} onPressedChange={(on) => toggle('has_website', on)}>
              Has website
            </FilterChip>
            {verifiedSearch ? (
              <FilterChip pressed={filters.verified === true} onPressedChange={(on) => toggle('verified', on)}>
                Verified email
              </FilterChip>
            ) : null}
          </div>

          <div className="flex min-w-[15rem] flex-1 items-center gap-3 sm:max-w-xs">
            <span id="min-score-label" className={cn('shrink-0 text-[13px]', scoredSearch ? 'text-text-1' : 'text-text-2')}>
              Minimum score
            </span>
            {scoredSearch ? (
              <>
                <Slider
                  value={scoreDraft}
                  min={0}
                  max={100}
                  step={5}
                  size="sm"
                  showValue={false}
                  label="Minimum score"
                  onValueChange={setScoreDraft}
                  onValueCommit={commitScore}
                  className="min-w-0 flex-1"
                />
                <output className="readout w-8 shrink-0 text-right text-[13px] text-text-0">{scoreDraft > 0 ? scoreDraft : 'any'}</output>
              </>
            ) : (
              <span className="text-[13px] text-text-2">this search was not scored</span>
            )}
          </div>

          {filtered ? (
            <button type="button" onClick={clearFilters} className="cursor-pointer rounded-sm text-[13px] text-text-1 underline underline-offset-4 hover:text-text-0">
              Clear filters
            </button>
          ) : null}
        </div>

        {page.error ? (
          <div className="p-4">
            <ErrorPanel error={page.error} title="The leads could not be loaded" onRetry={page.reload} />
          </div>
        ) : !shown ? (
          <div className="space-y-3 p-4" aria-busy="true" aria-label="Loading leads">
            {Array.from({ length: 6 }, (_, index) => (
              <Skeleton key={index} className="h-9 w-full" />
            ))}
          </div>
        ) : shown.leads.length === 0 ? (
          filtered ? (
            <EmptyState
              icon={
                <EmptyStateIllustration>
                  <IconSearchOff aria-hidden="true" className="size-7" stroke={1.5} />
                </EmptyStateIllustration>
              }
              title="No leads match these filters"
              description={`The search kept ${count(unfilteredTotal)} leads. Loosen a filter to see them.`}
              action={
                <Button variant="outline" size="sm" onClick={clearFilters}>
                  Clear filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              title="This search found no businesses"
              description="Nothing in the dataset matched this category in this region. Try a wider radius, a broader category or a nearby place."
            />
          )
        ) : (
          <div className={cn('md:max-lg:overflow-x-auto', page.loading && 'opacity-60 transition-opacity')} aria-busy={page.loading}>
            <table className="block w-full border-collapse md:table md:min-w-[58rem] md:table-fixed">
              <thead className="hidden md:table-header-group">
                <tr>
                  <th scope="col" className={cn(TH, 'w-[24%] pl-4')}>
                    Business
                  </th>
                  <th scope="col" className={cn(TH, 'w-[12%]')}>
                    Category
                  </th>
                  <th scope="col" className={cn(TH, 'w-[15%]')}>
                    Website
                  </th>
                  <th scope="col" className={cn(TH, 'w-[18%]')}>
                    Phones
                  </th>
                  <th scope="col" className={cn(TH, !scoredSearch && 'pr-4')}>
                    Emails
                  </th>
                  {scoredSearch ? (
                    <th scope="col" className={cn(TH, 'w-[5.5rem] pr-4 text-right')}>
                      Score
                    </th>
                  ) : null}
                </tr>
              </thead>
              <tbody className="block md:table-row-group">
                {shown.leads.map((lead) => (
                  <LeadRow
                    key={lead.id}
                    lead={lead}
                    selected={drawerOpen && selected?.id === lead.id}
                    showScore={scoredSearch}
                    threshold={threshold}
                    onOpen={openLead}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}

        {shown && shown.total > 0 ? (
          <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-surface-1 px-3.5 py-2.5 md:px-4">
            <p className="readout text-[12.5px] text-text-1" data-testid="lead-range">
              {count(first)} to {count(last)} of {count(total)}
            </p>
            <div className="flex items-center gap-2">
              <Select
                aria-label="Rows per page"
                options={SIZE_OPTIONS}
                value={String(pageSize)}
                onValueChange={(value) => {
                  setOffset(0)
                  setPageSize(Number(value))
                }}
                selectSize="sm"
                fullWidth={false}
                triggerClassName="w-[7.5rem]"
              />
              <Button
                variant="outline"
                size="sm"
                disabled={offset === 0}
                onClick={() => setOffset(Math.max(0, offset - pageSize))}
                leftIcon={<IconChevronLeft />}
                aria-label="Previous page"
              >
                Previous
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={offset + pageSize >= total}
                onClick={() => setOffset(offset + pageSize)}
                rightIcon={<IconChevronRight />}
                aria-label="Next page"
              >
                Next
              </Button>
            </div>
          </div>
        ) : null}
      </Panel>

      <p className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[12px] text-text-1">
        <span>Where each value came from:</span>
        <span className="inline-flex items-center gap-1.5">
          <ProvenanceMark kind="overture" /> open place data
        </span>
        <span className="inline-flex items-center gap-1.5">
          <ProvenanceMark kind="overture+site" /> dataset, also seen on the website
        </span>
        <span className="inline-flex items-center gap-1.5">
          <ProvenanceMark kind="page" /> found only on the website
        </span>
      </p>

      <LeadDrawer lead={selected} open={drawerOpen} onOpenChange={setDrawerOpen} scoreThreshold={threshold} />
    </section>
  )
}
