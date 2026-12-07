'use client'

import { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { Check, Copy } from '@phosphor-icons/react'
import { Eyebrow, LINK, Panel, PILLS, StatusPill, type Tone } from '@/components/settings/look'
import { Button } from '@/components/wensity/button'
import { day, mailLines, safeHref, telHref, verificationWords } from '@/lib/format'
import { groupContacts, type ContactGroup } from '@/lib/leads'
import type { Contact, LeadDetail as LeadDetailData } from '@/lib/types/api'
import { cn } from '@/lib/utils'
import { DraftPanel } from './draft-panel'
import { SourceTag, VerifiedBy } from './source-tag'

/* The verifier that answered rides on each email; the generated contract does not name it yet. */
type Checked = Contact & { verified_by?: string | null }

/** Copies a value; the icon becomes a tick and says "Copied" for a moment. */
function CopyValue({ value, what }: { value: string; what: string }) {
  const [copied, setCopied] = useState(false)
  const timer = useRef<number>(0)
  useEffect(() => () => window.clearTimeout(timer.current), [])
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
    } catch {
      return
    }
    setCopied(true)
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setCopied(false), 1600)
  }
  return (
    <Button variant="ghost" size="icon" onClick={copy} aria-label={copied ? 'Copied' : `Copy ${what}`} title={copied ? 'Copied' : 'Copy'} className="size-8 shrink-0 text-ink-2 max-sm:size-11">
      {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
      <span className="sr-only" role="status">{copied ? 'Copied' : ''}</span>
    </Button>
  )
}

const VERIFICATION_TONE: Record<string, Tone> = { ok: 'verified', catch_all: 'caution', unknown: 'caution' }

/** An email's check result as a pill: words and a dot, never colour alone. */
function Verification({ contact }: { contact: Contact }) {
  const tone = contact.verification ? (VERIFICATION_TONE[contact.verification] ?? 'danger') : 'neutral'
  return <StatusPill tone={tone}>{verificationWords(contact.verification)}</StatusPill>
}

function ContactRow({ group, kind, best }: { group: ContactGroup; kind: 'email' | 'phone'; best: boolean }) {
  // An address is scraped text: encoded, so "a@b.co?bcc=…" cannot add recipients or a body to the draft.
  const href = kind === 'email' ? `mailto:${encodeURIComponent(group.value).replace(/%40/g, '@')}` : telHref(group.value)
  const verified = kind === 'email' && group.best.verification === 'ok'
  return (
    <li className="border-b border-line py-3 first:pt-0 last:border-b-0 last:pb-0">
      <div className="flex items-center gap-2">
        <a href={href} className={cn('min-w-0 truncate font-medium text-ink underline decoration-line-strong underline-offset-2 transition-colors duration-200 hover:decoration-ink', kind === 'phone' && 'tabular font-mono text-[0.8125rem]')}>
          {group.value}
        </a>
        {best ? <StatusPill tone="flag" dot={false} mono>Best</StatusPill> : null}
        <span className="flex-1" />
        <CopyValue value={group.value} what={kind} />
      </div>
      <ul aria-label="Sources" className="mt-1.5 flex flex-wrap items-center gap-1.5">
        {group.sources.map((source) => {
          const page = safeHref(source.page)
          const chip = <SourceTag source={source.source} verified={verified} long />
          return (
            <li key={`${source.source}-${source.page ?? ''}`} className="flex items-center gap-1.5">
              {page ? (
                <a href={page} target="_blank" rel="noopener noreferrer nofollow" className="rounded-sm transition-colors duration-200 hover:[&>span]:border-flag hover:[&>span]:text-ink">
                  {chip}
                </a>
              ) : (
                chip
              )}
              {source.fetched_at ? <span className="tabular font-mono text-[11px] text-ink-3">{day(source.fetched_at)}</span> : null}
            </li>
          )
        })}
        {group.confirmed && group.sources.every((source) => source.source !== 'site_crawl') ? (
          <li>
            <StatusPill tone="neutral" mono>also on the website</StatusPill>
          </li>
        ) : null}
      </ul>
      {kind === 'email' ? (
        <div className="type-hint mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-ink-2">
          <Verification contact={group.best} />
          {(group.best as Checked).verified_by ? <VerifiedBy verifier={(group.best as Checked).verified_by as string} /> : null}
          {group.best.verified_at ? <span className="tabular font-mono text-[11px] text-ink-3">checked {day(group.best.verified_at)}</span> : null}
          {group.best.kind === 'personal' ? <span>Personal address</span> : group.best.kind === 'generic' ? <span>Shared inbox</span> : null}
        </div>
      ) : null}
    </li>
  )
}

const CRAWL: Record<string, string> = {
  blocked: 'The website could not be read (blocked).',
  robots: 'The website asks not to be read by programs, so it was not.',
  error: 'The website could not be read (it did not answer).',
  ok: 'The website was read and shows no email.',
}

/** One part of the lead on its own sheet card, named by a mono eyebrow. */
function Section({ title, hidden, children }: { title: string; hidden?: boolean; children: React.ReactNode }) {
  const id = `lead-${title.toLowerCase().replace(/[^a-z]+/g, '-')}`
  return (
    <Panel role="region" aria-labelledby={id} hidden={hidden} className="space-y-3 p-5 sm:p-5">
      <Eyebrow as="h3" id={id}>
        {title}
      </Eyebrow>
      {children}
    </Panel>
  )
}

/** Everything known about one business and where each fact came from. */
export function LeadDetail({ lead, loading, actions }: { lead: LeadDetailData; loading: boolean; actions?: React.ReactNode }) {
  const emails = groupContacts(lead.emails)
  const phones = groupContacts(lead.phones)
  const website = safeHref(lead.website)
  const address = [lead.address, lead.locality, lead.postcode, lead.region, lead.country].filter(Boolean).join(', ')

  return (
    <div className={cn('space-y-4', PILLS)}>
      <header className="space-y-2 pb-2">
        {lead.category ? <Eyebrow>{lead.category.replace(/_/g, ' ')}</Eyebrow> : null}
        <h2 className="font-display text-[1.75rem] leading-8 tracking-[-0.03em] text-ink">{lead.name}</h2>
        {address ? <p className="text-ink-2">{address}</p> : null}
        {website ? (
          <a href={website} target="_blank" rel="noopener noreferrer nofollow" className={cn(LINK, 'inline-block font-mono text-[0.8125rem]')}>
            {lead.domain ?? website}
          </a>
        ) : null}
        {actions ? <div className="flex flex-wrap gap-2 pt-2">{actions}</div> : null}
      </header>

      <Section title="Contact">
        {emails.length + phones.length > 0 ? (
          <ul>
            {emails.map((group, index) => (
              <ContactRow key={group.value} group={group} kind="email" best={index === 0 && emails.length > 1} />
            ))}
            {phones.map((group, index) => (
              <ContactRow key={group.value} group={group} kind="phone" best={index === 0 && phones.length > 1} />
            ))}
          </ul>
        ) : (
          <p className="text-ink-2">No email or phone found. {lead.crawl_status ? CRAWL[lead.crawl_status] : lead.website ? 'The website has not been read.' : 'No website is listed for this business.'}</p>
        )}
        {emails.length === 0 && phones.length > 0 && lead.crawl_status ? <p className="type-hint text-ink-2">{CRAWL[lead.crawl_status]}</p> : null}
      </Section>

      {lead.mail ? (
        <Section title="Email set-up">
          <ul className="space-y-1 text-ink-2">
            {mailLines(lead.mail).map((line, index) => (
              <li key={line} className={index === 0 ? 'text-ink' : undefined}>{line}</li>
            ))}
          </ul>
          <p className="type-hint text-ink-3">Read from the domain&rsquo;s public DNS when its emails were checked.</p>
        </Section>
      ) : null}

      {typeof lead.icp_score === 'number' ? (
        <Section title="Why this score">
          <p className="tabular font-display text-[2.5rem] leading-[2.75rem] tracking-[-0.03em] text-flag-text">{lead.icp_score}</p>
          <ul className="list-disc space-y-1 pl-5 text-ink-2 marker:text-ink-3">
            {(lead.icp_reasons ?? []).map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </Section>
      ) : null}

      {lead.outreach_opener ? (
        <Section title="Opener">
          <blockquote className="border-l-2 border-flag pl-3 text-ink">{lead.outreach_opener}</blockquote>
          <div className="flex items-center gap-2">
            <CopyValue value={lead.outreach_opener} what="opener" />
            <p className="type-hint text-ink-2">Drafted from the business&apos;s own website. Check it before sending.</p>
          </div>
        </Section>
      ) : null}

      <DraftPanel lead={lead} />

      <Section title="Sources">
        <ul className="divide-y divide-line">
          {lead.sources.map((source) => (
            <li key={source.source} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2 first:pt-0 last:pb-0">
              <SourceTag source={source.source} long />
              <span className="tabular font-mono text-[11px] text-ink-3">
                {source.source_id ? `${source.source_id} · ` : ''}fetched {day(source.fetched_at)}
              </span>
            </li>
          ))}
        </ul>
      </Section>

      <Section title="Activity">
        {loading ? (
          <div aria-busy="true" className="appear-late space-y-2">
            <div className="h-3 w-48 rounded-full bg-paper-sunk" />
            <div className="h-3 w-32 rounded-full bg-paper-sunk" />
          </div>
        ) : (
          <ul className="space-y-1.5 text-ink-2">
            {lead.activity.searches.map((search) => (
              <li key={search.id}>
                Found in{' '}
                <Link href={`/app/searches/${search.id}`} className={LINK}>
                  {search.name ?? `a search on ${day(search.created_at)}`}
                </Link>
              </li>
            ))}
            {lead.activity.lists.map((list) => (
              <li key={list.id}>In the list {list.name}</li>
            ))}
            {lead.activity.pushes.map((push) => (
              <li key={push.connection_id}>
                Sent to {push.provider} on <span className="tabular font-mono text-[0.75rem]">{day(push.at)}</span>
                {push.error_message ? <span className="text-danger">: {push.error_message}</span> : ''}
              </li>
            ))}
            {lead.activity.pushes.length === 0 ? <li>Not sent anywhere yet.</li> : null}
          </ul>
        )}
      </Section>
    </div>
  )
}
