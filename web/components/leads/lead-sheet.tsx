'use client'

import { CaretDown, CaretUp, ArrowSquareOut } from '@phosphor-icons/react'
import { LinkButton } from '@/components/shell/link-button'
import { Button } from '@/components/wensity/button'
import { Sheet, SheetBody, SheetContent, SheetHeader, SheetTitle } from '@/components/wensity/sheet'
import { ApiError } from '@/lib/api-error'
import { useLead } from '@/lib/client/queries/leads'
import type { Lead } from '@/lib/types/api'
import { PILLS } from '@/components/settings/look'
import { LeadDetail } from './lead-detail'

interface Props {
  leadId: string | null
  /** The table's loaded rows, for stepping and for showing the header before the full lead arrives. */
  rows: Lead[]
  onStep: (id: string) => void
  onClose: () => void
  onSend: (lead: Lead) => void
  onLeaveOut: (lead: Lead) => void
}

/** The lead over the table: the table stays mounted behind it, and the back button closes it. */
export function LeadSheet({ leadId, rows, onStep, onClose, onSend, onLeaveOut }: Props) {
  const index = leadId ? rows.findIndex((row) => row.id === leadId) : -1
  const row = index >= 0 ? rows[index] : undefined
  const lead = useLead(leadId, row)
  const previous = index > 0 ? rows[index - 1] : undefined
  const next = index >= 0 && index < rows.length - 1 ? rows[index + 1] : undefined
  const gone = lead.error instanceof ApiError && lead.error.status === 404

  return (
    <Sheet open={leadId !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" accessibilityTitle="Business details" className={`w-[min(100vw,520px)] bg-paper ${PILLS}`}>
        <SheetHeader className="flex flex-row items-center gap-1 py-3 pr-14">
          <SheetTitle className="sr-only">{lead.data?.name ?? 'Business details'}</SheetTitle>
          <Button variant="ghost" size="icon" disabled={!previous} onClick={() => previous && onStep(previous.id)} aria-label="Previous business">
            <CaretUp aria-hidden="true" />
          </Button>
          <Button variant="ghost" size="icon" disabled={!next} onClick={() => next && onStep(next.id)} aria-label="Next business">
            <CaretDown aria-hidden="true" />
          </Button>
          {index >= 0 ? <span className="tabular font-mono text-[11px] uppercase tracking-[0.08em] text-ink-3">{index + 1} of {rows.length} loaded</span> : null}
          <span className="flex-1" />
          {leadId ? (
            <LinkButton href={`/app/leads/${leadId}`} variant="ghost" size="icon" aria-label="Open as a page" title="Open as a page">
              <ArrowSquareOut aria-hidden="true" />
            </LinkButton>
          ) : null}
        </SheetHeader>
        <SheetBody className="flex-1 overflow-y-auto">
          {lead.data ? (
            <LeadDetail
              lead={lead.data}
              loading={lead.isPlaceholderData}
              actions={
                <>
                  <Button size="sm" onClick={() => onSend(lead.data)}>Send</Button>
                  <Button size="sm" variant="outline" onClick={() => onLeaveOut(lead.data)}>Leave out</Button>
                </>
              }
            />
          ) : gone ? (
            <p className="text-ink-2">This business is not available.</p>
          ) : lead.isError ? (
            <div role="alert" className="space-y-3">
              <p className="type-strong text-ink">This business could not be loaded.</p>
              {lead.error instanceof ApiError && lead.error.requestId ? <p className="type-hint text-ink-3">Request {lead.error.requestId}</p> : null}
              <Button variant="outline" onClick={() => lead.refetch()}>Try again</Button>
            </div>
          ) : (
            <div aria-busy="true" aria-label="Loading" className="appear-late space-y-3">
              <div className="h-6 w-64 rounded-control bg-paper-sunk" />
              <div className="h-4 w-80 max-w-full rounded-control bg-paper-sunk" />
              <div className="h-24 w-full rounded-float bg-paper-sunk" />
            </div>
          )}
        </SheetBody>
      </SheetContent>
    </Sheet>
  )
}
