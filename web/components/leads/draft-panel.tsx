'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Sparkle } from '@phosphor-icons/react'
import { CodeChip, Eyebrow, LINK, Panel, StatusPill } from '@/components/settings/look'
import { USAGE_HREF } from '@/components/shell/nav'
import { CopyButton } from '@/components/osui/copy-button'
import { Alert } from '@/components/wensity/alert'
import { Badge } from '@/components/wensity/badge'
import { Button } from '@/components/wensity/button'
import { Input } from '@/components/wensity/input'
import { Switch } from '@/components/wensity/switch'
import { Textarea } from '@/components/wensity/text-area'
import { ApiError } from '@/lib/api-error'
import { creditsKey, useCredits, useSession } from '@/lib/client/queries/session'
import { draftLead } from '@/lib/client/resources'
import { count } from '@/lib/format'
import type { DraftRequest, EmailDraft, LeadDetail } from '@/lib/types/api'

/* The osui copy key as an outline pill on the sheet: no keycap shadow, ink on hover. */
const COPY =
  'h-8 rounded-full border-line-strong bg-transparent px-3 text-xs text-ink-2 shadow-none hover:border-ink hover:text-ink active:bg-transparent active:shadow-none [&_svg]:filter-none'

const credits = (n: number) => `${count(n)} ${n === 1 ? 'credit' : 'credits'}`

/** The answer to a failed draft, in words; a short balance names what it has and what it needs. */
function Refusal({ error }: { error: unknown }) {
  if (error instanceof ApiError && error.code === 'insufficient_credits') {
    const balance = typeof error.details.balance === 'number' ? error.details.balance : null
    const needed = typeof error.details.needed === 'number' ? error.details.needed : null
    return (
      <Alert variant="warning" density="compact" className="shadow-none" title="Not enough credits for this draft">
        {needed !== null && balance !== null ? `It needs ${credits(needed)} and ${credits(balance)} are left. ` : null}
        <Link href={USAGE_HREF} className={LINK}>
          See usage and credits
        </Link>
      </Alert>
    )
  }
  const words =
    error instanceof ApiError && error.status === 404
      ? 'This business is no longer in your leads, or it is on your suppression list, so nothing was drafted.'
      : error instanceof Error
        ? error.message
        : 'The draft could not be made. Try again.'
  return <Alert variant="error" density="compact" className="shadow-none" title="No draft" description={words} />
}

/** One drafted email: the subject, the body line by line, and a copy key at the bottom right. */
function Email({ subject, body, label }: { subject: string; body: string; label: string }) {
  return (
    <div className="min-w-0 space-y-3">
      <div className="flex items-baseline gap-3 border-b border-line pb-2">
        <span className="eyebrow w-16 shrink-0 text-ink-3">Subject</span>
        <p className="min-w-0 flex-1 font-medium text-ink">{subject}</p>
      </div>
      <div className="whitespace-pre-wrap text-[0.9375rem] leading-6 text-ink">{body}</div>
      <div className="flex justify-end">
        <CopyButton value={`${subject}\n\n${body}`} label={`Copy ${label}`} className={COPY} />
      </div>
    </div>
  )
}

/** What the draft leans on, and what its check found: the side note beside the email. */
function Why({ draft }: { draft: EmailDraft }) {
  return (
    <aside aria-label="Why this draft" className="min-w-0 space-y-3 border-line @2xl:border-l @2xl:border-dashed @2xl:pl-5">
      <p className="flex items-center gap-2 text-[0.8125rem] font-medium text-ink">
        <span aria-hidden="true" className="size-1.5 bg-flag" />
        Grounded in
      </p>
      {draft.facts_used.length > 0 ? (
        <ul className="flex flex-wrap gap-1.5">
          {draft.facts_used.map((fact) => (
            <li key={fact} className="max-w-full">
              <CodeChip className="h-auto min-h-[1.375rem] max-w-full whitespace-normal py-0.5 text-left [&>span:last-child]:whitespace-normal">{fact}</CodeChip>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[0.8125rem] text-ink-3">No facts about this business were used.</p>
      )}
      {draft.generated_by === 'template' ? (
        <p className="text-[0.8125rem] text-ink-2">Template — no AI provider is set up, so this was free.</p>
      ) : (
        <p className="font-mono text-[11px] text-ink-3">
          {draft.model ? `${draft.model} · ` : ''}
          {credits(draft.credits_charged)}
        </p>
      )}
    </aside>
  )
}

/** The follow-ups, as a small timeline: the day each goes, its subject and body. */
function FollowUps({ draft }: { draft: EmailDraft }) {
  if (draft.sequence.length === 0) return null
  return (
    <div className="space-y-3 border-t border-line pt-4">
      <Eyebrow as="h4">Follow-ups</Eyebrow>
      <ol className="space-y-5">
        {draft.sequence.map((step) => (
          <li key={step.step} className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-3">
            <div className="flex flex-col items-start gap-1.5">
              <Badge variant="outline" size="sm" radius="sm" className="border-line bg-paper-sunk font-mono text-[11px] font-normal text-ink-2">
                day +{step.delay_days}
              </Badge>
              <span aria-hidden="true" className="ml-3 w-px flex-1 bg-line" />
            </div>
            <div className="min-w-0 space-y-2">
              <Email subject={step.subject} body={step.body} label={`follow-up ${step.step}`} />
              {step.gate.passed ? null : <Issues issues={step.gate.issues} />}
            </div>
          </li>
        ))}
      </ol>
    </div>
  )
}

function Issues({ issues }: { issues: string[] }) {
  return (
    <Alert variant="warning" density="compact" className="shadow-none" title="Read this before you send it">
      <ul className="list-disc space-y-0.5 pl-4">
        {issues.map((issue) => (
          <li key={issue}>{issue}</li>
        ))}
      </ul>
    </Alert>
  )
}

/** Draft an opener (and follow-ups) to this business from what is known about it. Nothing is sent. */
export function DraftPanel({ lead }: { lead: LeadDetail }) {
  const queryClient = useQueryClient()
  const orgId = useSession().org?.id ?? null
  const perDraft = useCredits()?.costs.per_draft ?? 1
  const [offer, setOffer] = useState('')
  const [tone, setTone] = useState('')
  const [senderName, setSenderName] = useState('')
  const [senderCompany, setSenderCompany] = useState('')
  const [sequence, setSequence] = useState(false)
  const draft = useMutation({
    mutationFn: (body: DraftRequest) => draftLead(lead.id, body),
    onSettled: () => queryClient.invalidateQueries({ queryKey: creditsKey(orgId) }),
  })
  const cost = perDraft * (sequence ? 2 : 1)
  const result = draft.data?.lead_id === lead.id ? draft.data : null

  function submit() {
    const text = (value: string) => value.trim() || null
    draft.mutate({ offer: text(offer), tone: text(tone), sender_name: text(senderName), sender_company: text(senderCompany), sequence })
  }

  return (
    <Panel role="region" aria-labelledby="lead-draft" className="@container space-y-5 p-5 sm:p-5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <Eyebrow as="h3" id="lead-draft">
            Draft an opener
          </Eyebrow>
          <p className="text-[0.8125rem] text-ink-2">Written from what is known about this business. You copy it; nothing is sent.</p>
        </div>
        {result ? <StatusPill tone={result.gate.passed ? 'verified' : 'caution'}>{result.gate.passed ? 'Checked' : 'Needs a look'}</StatusPill> : null}
      </div>

      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault()
          if (!draft.isPending) submit()
        }}
      >
        <Textarea
          label="What you offer (optional)"
          value={offer}
          onChange={(event) => setOffer(event.target.value)}
          maxLength={1000}
          minRows={2}
          autoResize
          textareaSize="sm"
          placeholder="We fit commercial kitchens with low-energy extraction."
          hint="One or two sentences. Left empty, the opener is about them only."
        />
        <div className="grid gap-4 @xl:grid-cols-3">
          <Input label="Tone (optional)" value={tone} onChange={(event) => setTone(event.target.value)} maxLength={100} placeholder="Warm, brief" autoComplete="off" />
          <Input label="Your name (optional)" value={senderName} onChange={(event) => setSenderName(event.target.value)} maxLength={120} autoComplete="name" />
          <Input label="Your company (optional)" value={senderCompany} onChange={(event) => setSenderCompany(event.target.value)} maxLength={200} autoComplete="organization" />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Switch checked={sequence} onCheckedChange={(checked) => setSequence(Boolean(checked))} label="Include follow-ups" description="Two more emails, for the days after." />
          <Button type="submit" loading={draft.isPending} leftIcon={<Sparkle aria-hidden="true" />}>
            {result ? 'Draft again' : 'Draft'} · {credits(cost)}
          </Button>
        </div>
        <p className="font-mono text-[11px] text-ink-3">Free when no AI provider is set up: a template is used instead.</p>
      </form>

      {draft.isError ? <Refusal error={draft.error} /> : null}

      {result ? (
        <div className="space-y-5 border-t border-line pt-5" aria-live="polite">
          <div className="grid gap-5 @2xl:grid-cols-[minmax(0,1fr)_14rem]">
            <div className="min-w-0 space-y-3">
              <Email subject={result.subject} body={result.body} label="opener" />
              {result.gate.passed ? null : <Issues issues={result.gate.issues} />}
            </div>
            <Why draft={result} />
          </div>
          <FollowUps draft={result} />
        </div>
      ) : null}
    </Panel>
  )
}
