'use client'

import { useState } from 'react'
import Link from 'next/link'
import { CaretDown } from '@phosphor-icons/react'
import { Badge } from '@/components/wensity/badge'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/wensity/collapsible'
import { Input } from '@/components/wensity/input'
import { Slider } from '@/components/wensity/slider'
import { Switch } from '@/components/wensity/switch'
import { count, credits } from '@/lib/format'
import { optionsSummary, type SearchDraft } from '@/lib/search-draft'
import { DEFAULT_SEARCH_CALLS, PLACES_PER_CALL, orgCallCap, readyForSearch } from '@/lib/sources'
import type { Costs, Estimate, Meta } from '@/lib/types/api'
import type { Source } from '@/lib/types/sources'
import { cn } from '@/lib/utils'

interface Props {
  draft: SearchDraft
  onChange: (patch: Partial<SearchDraft>) => void
  features: Meta['features']
  costs: Costs | null
  /** On a first search the "how many" control sits here, with its value in the summary. */
  limit?: { control: React.ReactNode; summary: string }
  /** A source on the organisation's own key, when the platform offers one; `calls` is the cap the search will send. */
  ownKey?: { source: Source; calls: number | null; estimate?: Estimate['provider_calls'][number] }
  /** Enrichers on the organisation's own key (Apollo, Prospeo) the platform offers. */
  enrichers?: Source[]
}

const SOURCES_HREF = '/app/settings/sources'
const LINK = 'text-ink underline decoration-line-strong underline-offset-2 hover:decoration-ink'

/** Off for each search until switched on: the API never uses a source billed to the organisation unless the search names it. */
function OwnKeySource({ draft, onChange, source, calls, estimate }: Pick<Props, 'draft' | 'onChange'> & NonNullable<Props['ownKey']>) {
  if (!readyForSearch(source)) {
    return (
      <p className="type-hint text-ink-2">
        {source.label} can add businesses the open data misses, on a key of your own.{' '}
        <Link href={SOURCES_HREF} className={LINK}>
          Set it up in Data sources
        </Link>
      </p>
    )
  }
  const most = orgCallCap(source)
  const cap = calls ?? most
  return (
    <div className="space-y-3">
      <Switch
        checked={draft.google}
        onCheckedChange={(google) => onChange({ google })}
        label={`Also look in ${source.label}, with your own key`}
        description="Off unless you switch it on for this search. Its provider bills you for each request."
        switchSize="sm"
      />
      {draft.google ? (
        <div className="space-y-2">
          {source.licence.resale === 'customer_risk' ? (
            <p className="flex flex-wrap items-center gap-2 text-ink-2">
              <Badge variant="warning" size="sm">Stored at your risk</Badge>
              <Link href={SOURCES_HREF} className={`type-hint ${LINK}`}>
                What you accepted
              </Link>
            </p>
          ) : null}
          <Input
            label="Requests for this search, at most"
            hint={`${most === null ? '' : `Your organisation allows up to ${count(most)}. `}Each request returns up to ${PLACES_PER_CALL} businesses.`}
            inputMode="numeric"
            placeholder={String(most ?? DEFAULT_SEARCH_CALLS)}
            value={draft.googleCalls === null ? '' : String(draft.googleCalls)}
            onChange={(event) => {
              const typed = Number(event.target.value.replace(/\D/g, ''))
              onChange({ googleCalls: typed >= 1 ? Math.min(typed, most ?? typed) : null })
            }}
            className="max-w-[12rem]"
          />
          {cap !== null ? (
            <p className="type-hint text-ink-2">
              At most {count(cap)} requests, so up to {count(cap * PLACES_PER_CALL)} businesses from {source.label}.
              {estimate?.est_cost_usd != null ? ` About $${estimate.est_cost_usd.toFixed(2)} at the provider's list price.` : ''}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

const DEFAULT_CONFIDENCE = 0.6

/** Everything a first search does not need. Paid options are never on by default. */
/** One switch per enricher on the organisation's key: asked before the platform's finders, billed by its provider. */
function OwnKeyEnrichers({ draft, onChange, enrichers }: Pick<Props, 'draft' | 'onChange'> & { enrichers: Source[] }) {
  const ready = enrichers.filter(readyForSearch)
  if (!ready.length) {
    return (
      <p className="type-hint text-ink-2">
        Apollo or Prospeo can find more emails on a key of your own.{' '}
        <Link href={SOURCES_HREF} className={LINK}>
          Set one up in Data sources
        </Link>
      </p>
    )
  }
  return (
    <>
      {ready.map((source) => (
        <Switch
          key={source.name}
          checked={draft.enrichers.includes(source.name)}
          onCheckedChange={(on) => onChange({ enrichers: on ? [...draft.enrichers, source.name] : draft.enrichers.filter((name) => name !== source.name) })}
          label={`Also ask ${source.label} for emails, with your key`}
          description={`Asked before the paid finders, for businesses still without an email. ${source.label} bills you for each lookup; it costs no credits.`}
          switchSize="sm"
        />
      ))}
    </>
  )
}

export function MoreOptions({ draft, onChange, features, costs, limit, ownKey, enrichers }: Props) {
  const changed = optionsSummary(draft)
  const summary = limit ? [limit.summary, ...changed] : changed
  const [open, setOpen] = useState(changed.length > 0)
  const [advanced, setAdvanced] = useState(draft.minConfidence !== null)

  return (
    <Collapsible open={open} onOpenChange={setOpen} variant="inline">
      <CollapsibleTrigger hideIcon className="-ml-2 min-h-9 w-auto cursor-pointer px-2 text-ink-2 hover:text-ink">
        <span className="flex items-center gap-1.5">
        <CaretDown aria-hidden="true" className={cn('size-4 transition-transform duration-[var(--dur-move)]', open && 'rotate-180')} />
        <span>More options{summary.length ? ` · ${summary.join(', ')}` : ''}</span>
        </span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="mt-3 space-y-5 rounded-float border border-line bg-paper-raised p-5">
          {limit?.control}
          <Switch
            checked={draft.crawl}
            onCheckedChange={(crawl) => onChange({ crawl })}
            label="Read each business's website for an email and phone"
            description={draft.crawl ? 'On. This is where most emails come from.' : 'Off. The search is faster and leaves more blanks.'}
            switchSize="sm"
          />
          {features.verification ? (
            <>
              <Switch
                checked={draft.verify}
                onCheckedChange={(verify) => onChange({ verify, onlyVerified: verify ? draft.onlyVerified : false })}
                label="Check that each email can receive mail"
                description={costs ? `Costs ${credits(costs.per_verified_email)} for each email checked.` : undefined}
                switchSize="sm"
              />
              {draft.verify ? (
                <Switch checked={draft.onlyVerified} onCheckedChange={(onlyVerified) => onChange({ onlyVerified })} label="Only keep verified emails" switchSize="sm" />
              ) : null}
            </>
          ) : null}
          {features.email_finding ? (
            <Switch
              checked={draft.findEmails}
              onCheckedChange={(findEmails) => onChange({ findEmails })}
              label="Find missing emails with paid finders"
              description={`For a business whose website shows no email, ask the email finders in turn, cheapest first, until one gives a checked address.${costs ? ` Costs ${credits(costs.per_found_email)} for each email found.` : ''}`}
              switchSize="sm"
            />
          ) : null}
          {enrichers?.length ? <OwnKeyEnrichers draft={draft} onChange={onChange} enrichers={enrichers} /> : null}
          <Switch
            checked={draft.includePersonal}
            onCheckedChange={(includePersonal) => onChange({ includePersonal })}
            label="Include personal-looking addresses"
            description="Left out by default: an address like jane@ belongs to a person, and shared inboxes are the safer ones to write to."
            switchSize="sm"
          />
          {ownKey ? <OwnKeySource draft={draft} onChange={onChange} {...ownKey} /> : null}
          {!features.verification || !features.scoring ? (
            <p className="type-hint text-ink-3">
              {!features.verification && !features.scoring ? 'Email checking and scoring are not available yet.' : !features.scoring ? 'Scoring is not available yet.' : 'Email checking is not available yet.'}
            </p>
          ) : null}

          <Collapsible open={advanced} onOpenChange={setAdvanced} variant="inline">
            <CollapsibleTrigger hideIcon className="-ml-2 min-h-9 w-auto cursor-pointer px-2 text-ink-2 hover:text-ink">
              <span className="flex items-center gap-1.5">
              <CaretDown aria-hidden="true" className={cn('size-4 transition-transform duration-[var(--dur-move)]', advanced && 'rotate-180')} />
              Advanced
              </span>
            </CollapsibleTrigger>
            <CollapsibleContent>
              <div className="space-y-2 pt-3">
                <Slider
                  label="Minimum listing confidence"
                  value={Math.round((draft.minConfidence ?? DEFAULT_CONFIDENCE) * 100)}
                  min={0}
                  max={100}
                  step={5}
                  size="sm"
                  showValue
                  formatValue={(value) => `${value}%`}
                  onValueChange={(value) => onChange({ minConfidence: value / 100 === DEFAULT_CONFIDENCE ? null : value / 100 })}
                />
                <p className="type-hint text-ink-2">How sure the sources are that a listing is a real, open business. Higher finds fewer.</p>
              </div>
            </CollapsibleContent>
          </Collapsible>
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}
