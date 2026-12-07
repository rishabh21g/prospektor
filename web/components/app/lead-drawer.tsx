'use client'

import { IconExternalLink, IconMail, IconMapPin, IconPhone, IconWorld } from '@tabler/icons-react'
import { SourceTag } from '@/components/source-tag'
import { Badge, type BadgeVariant } from '@/components/wensity/badge'
import { Sheet, SheetBody, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/wensity/sheet'
import type { Contact, IcpSignals, Lead } from '@/lib/app/api'
import { day, host, pathOf, provenance } from '@/lib/app/format'
import { cn } from '@/lib/utils'
import { CopyValue } from './bits'

const CRAWL_STATUS: Record<string, string> = {
  ok: 'Website read',
  blocked: 'The website blocked the crawler',
  robots: 'The website asks crawlers to stay out, so it was not read',
  error: 'The website could not be read',
}

const VERIFICATION: Record<string, { label: string; variant: BadgeVariant }> = {
  ok: { label: 'verified', variant: 'success' },
  catch_all: { label: 'catch-all domain', variant: 'warning' },
  invalid: { label: 'invalid', variant: 'danger' },
  disposable: { label: 'disposable', variant: 'danger' },
  unknown: { label: 'verifier unsure', variant: 'neutral' },
}

function ExternalLink({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      className={cn('inline-flex min-w-0 items-center gap-1 rounded-sm text-primary-text underline-offset-4 hover:underline', className)}
    >
      <span className="min-w-0 break-all">{children}</span>
      <IconExternalLink aria-hidden="true" className="size-3.5 shrink-0" stroke={1.7} />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  )
}

function Section({ title, icon: Icon, count, children }: { title: string; icon?: typeof IconWorld; count?: number; children: React.ReactNode }) {
  return (
    <section className="border-t border-line-soft py-4 first:border-t-0 first:pt-0">
      <h3 className="mb-2.5 flex items-center gap-2 text-[13px] font-semibold text-text-0">
        {Icon ? <Icon aria-hidden="true" className="size-4 text-text-2" stroke={1.7} /> : null}
        {title}
        {count !== undefined ? <span className="readout font-normal text-text-2">{count}</span> : null}
      </h3>
      {children}
    </section>
  )
}

function Fact({ children }: { children: React.ReactNode }) {
  return <span className="text-[12px] text-text-1">{children}</span>
}

function ContactRow({ contact, isEmail }: { contact: Contact; isEmail: boolean }) {
  const kind = provenance(contact)
  const verification = contact.verification ? (VERIFICATION[contact.verification] ?? { label: contact.verification, variant: 'neutral' as const }) : null
  return (
    <li className="py-2.5 first:pt-0 last:pb-0">
      <div className="flex items-start justify-between gap-3">
        <span className="readout min-w-0 break-all pt-1 text-[13.5px] text-text-0">{contact.value}</span>
        <CopyValue value={contact.value} />
      </div>
      <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
        <SourceTag source={kind} page={contact.page ? (pathOf(contact.page) === '/' ? 'home page' : pathOf(contact.page)) : 'site'} />
        {isEmail && contact.kind ? <Fact>{contact.kind} address</Fact> : null}
        {isEmail ? (
          <Fact>
            {contact.mx === true ? 'domain accepts mail' : contact.mx === false ? 'domain does not accept mail' : 'mail domain not checked'}
          </Fact>
        ) : null}
        {verification ? (
          <Badge variant={verification.variant} size="sm" radius="sm" className="h-5 px-1.5">
            {verification.label}
          </Badge>
        ) : null}
        {contact.fetched ? <Fact>fetched {day(contact.fetched)}</Fact> : null}
      </div>
      <p className="mt-1.5 text-[12px] leading-relaxed text-text-1">
        {kind === 'page' && contact.page ? (
          <>
            Found on <ExternalLink href={contact.page}>{contact.page}</ExternalLink>
          </>
        ) : kind === 'page' ? (
          "Found on the business's own website."
        ) : kind === 'overture+site' ? (
          <>
            Listed in the open place data and confirmed on the business&rsquo;s website
            {contact.page ? (
              <>
                : <ExternalLink href={contact.page}>{contact.page}</ExternalLink>
              </>
            ) : (
              '.'
            )}
          </>
        ) : (
          'Listed in the open place data. Not seen on the website.'
        )}
      </p>
    </li>
  )
}

function Signals({ signals }: { signals: IcpSignals }) {
  const yesNo = (value: boolean | null | undefined) => (value === true ? 'yes' : value === false ? 'no' : 'the site does not say')
  const rows: [string, string][] = [
    ['Services', signals.services?.length ? signals.services.join(', ') : 'the site does not say'],
    ['Online booking', yesNo(signals.online_booking)],
    ['Several locations', yesNo(signals.multi_location)],
    ['Size', signals.size ?? 'the site does not say'],
  ]
  if (signals.other?.length) rows.push(['Also noted', signals.other.join(', ')])
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 text-[13px]">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-text-1">{label}</dt>
          <dd className="text-text-0">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

interface LeadDrawerProps {
  lead: Lead | null
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Leads scoring at least this were given an opener. */
  scoreThreshold: number
}

export function LeadDrawer({ lead, open, onOpenChange, scoreThreshold }: LeadDrawerProps) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-[min(100vw,34rem)] bg-card" accessibilityTitle="Lead details">
        {lead ? <LeadDetail lead={lead} scoreThreshold={scoreThreshold} /> : null}
      </SheetContent>
    </Sheet>
  )
}

function LeadDetail({ lead, scoreThreshold }: { lead: Lead; scoreThreshold: number }) {
  const place = [lead.address, lead.locality, lead.region, lead.postcode, lead.country].filter(Boolean).join(', ')
  const scored = lead.icp_score !== null && lead.icp_score !== undefined
  return (
    <>
      <SheetHeader className="pr-12 sm:py-4">
        <SheetTitle className="heading text-xl">{lead.name}</SheetTitle>
        <SheetDescription className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1">
          {lead.category ? <span className="readout text-[12px]">{lead.category}</span> : null}
          <span className="text-[12px]">dataset confidence {Math.round(lead.confidence * 100)}%</span>
        </SheetDescription>
      </SheetHeader>
      <SheetBody data-testid="lead-detail">
        {scored ? (
          <Section title="Fit with your ideal customer">
            <div className="flex items-baseline gap-2">
              <span className="readout text-3xl font-semibold text-text-0" data-testid="lead-score">
                {lead.icp_score}
              </span>
              <span className="text-[13px] text-text-1">out of 100</span>
            </div>
            {lead.icp_reasons?.length ? (
              <ul className="mt-2.5 list-disc space-y-1 pl-5 text-[13px] leading-relaxed text-text-0 marker:text-text-2">
                {lead.icp_reasons.map((reason) => (
                  <li key={reason}>{reason}</li>
                ))}
              </ul>
            ) : null}
            {lead.icp_signals ? (
              <div className="mt-3 rounded-md border border-line-soft bg-surface-1 p-3">
                <p className="mb-2 text-[12px] text-text-1">Read from the website</p>
                <Signals signals={lead.icp_signals} />
              </div>
            ) : null}
          </Section>
        ) : null}

        {lead.outreach_opener || lead.outreach_angle ? (
          <Section title="Drafted opener">
            {lead.outreach_angle ? <p className="text-[13px] leading-relaxed text-text-1">Angle: {lead.outreach_angle}</p> : null}
            {lead.outreach_opener ? (
              <div className="mt-2.5 rounded-md border border-strike/60 bg-strike/10 p-3">
                <p className="whitespace-pre-wrap text-[13.5px] leading-relaxed text-text-0">{lead.outreach_opener}</p>
                <div className="mt-2.5 flex items-center justify-between gap-3">
                  <span className="text-[12px] text-text-1">A draft written by AI. Read it before you send it.</span>
                  <CopyValue value={lead.outreach_opener} label="Copy opener" />
                </div>
              </div>
            ) : null}
          </Section>
        ) : scored ? (
          <Section title="Drafted opener">
            <p className="text-[13px] leading-relaxed text-text-1">
              None: openers are drafted for leads scoring {scoreThreshold} or more.
            </p>
          </Section>
        ) : null}

        <Section title="Website" icon={IconWorld}>
          {lead.website ? (
            <div className="flex items-start justify-between gap-3">
              <ExternalLink href={lead.website} className="readout pt-1 text-[13.5px]">
                {lead.website}
              </ExternalLink>
              <CopyValue value={lead.website} />
            </div>
          ) : (
            <p className="text-[13px] text-text-1">No website listed.</p>
          )}
          {lead.crawl_status ? (
            <p className={cn('mt-1.5 text-[12px]', lead.crawl_status === 'ok' ? 'text-text-1' : 'text-warning')}>
              {CRAWL_STATUS[lead.crawl_status] ?? `Crawl status: ${lead.crawl_status}`}
            </p>
          ) : lead.website ? (
            <p className="mt-1.5 text-[12px] text-text-1">Not read: this search did not crawl websites.</p>
          ) : null}
        </Section>

        <Section title="Emails" icon={IconMail} count={lead.emails.length}>
          {lead.emails.length ? (
            <ul className="divide-y divide-line-soft">
              {lead.emails.map((contact) => (
                <ContactRow key={contact.value} contact={contact} isEmail />
              ))}
            </ul>
          ) : (
            <p className="text-[13px] text-text-1">No email found.</p>
          )}
        </Section>

        <Section title="Phones" icon={IconPhone} count={lead.phones.length}>
          {lead.phones.length ? (
            <ul className="divide-y divide-line-soft">
              {lead.phones.map((contact) => (
                <ContactRow key={contact.value} contact={contact} isEmail={false} />
              ))}
            </ul>
          ) : (
            <p className="text-[13px] text-text-1">No phone found.</p>
          )}
        </Section>

        <Section title="Address" icon={IconMapPin}>
          {place ? (
            <div className="flex items-start justify-between gap-3">
              <p className="pt-1 text-[13.5px] leading-relaxed text-text-0">{place}</p>
              <CopyValue value={place} />
            </div>
          ) : (
            <p className="text-[13px] text-text-1">No address listed.</p>
          )}
          <p className="mt-1.5 text-[12px] text-text-1">
            <span className="readout">
              {lead.lat.toFixed(5)}, {lead.lng.toFixed(5)}
            </span>{' '}
            <ExternalLink href={`https://www.openstreetmap.org/?mlat=${lead.lat}&mlon=${lead.lng}#map=17/${lead.lat}/${lead.lng}`}>
              Open on a map
            </ExternalLink>
          </p>
        </Section>

        {lead.socials?.length ? (
          <Section title="Social profiles" count={lead.socials.length}>
            <ul className="space-y-1.5 text-[13px]">
              {lead.socials.map((url) => (
                <li key={url}>
                  <ExternalLink href={url}>{`${host(url)}${pathOf(url)}`}</ExternalLink>
                </li>
              ))}
            </ul>
          </Section>
        ) : null}
      </SheetBody>
    </>
  )
}
