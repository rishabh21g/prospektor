/* The mock backend's email drafts (POST /leads/{id}/draft, PROSPEKTOR_API_MOCK=1). Invented
   words from the lead's own fields; nothing is sent. PROSPEKTOR_MOCK_NO_AI=1 answers with the free
   template, as the API does with no AI provider set up. */

import type { DraftRequest, EmailDraft } from '@/lib/types/api'
import { adjustBalance, balanceOf, caller as callerOf, COSTS, MockError } from './store'
import { lead as leadOf } from './world'

const MODEL = 'mock-writer-1'
const noAi = () => ['1', 'true', 'yes'].includes((process.env.PROSPEKTOR_MOCK_NO_AI ?? '').toLowerCase())
const clip = (value: unknown, max: number) => (typeof value === 'string' && value.trim() ? value.trim().slice(0, max) : null)

/* As the API's check: a pushy word or a missing name is reported, not fixed. */
function gate(body: string, sender: string | null): EmailDraft['gate'] {
  const issues: string[] = []
  if (/\b(urgent|guarantee|act now)\b/i.test(body)) issues.push('It makes a claim or a push the business has no reason to believe.')
  if (!sender) issues.push('It is not signed: add your name before you send it.')
  return { passed: issues.length === 0, issues }
}

export function draft(token: string | undefined, leadId: string, raw: Record<string, unknown>): EmailDraft {
  const caller = callerOf(token)
  const request: DraftRequest = {
    offer: clip(raw.offer, 1000),
    tone: clip(raw.tone, 100),
    sender_name: clip(raw.sender_name, 120),
    sender_company: clip(raw.sender_company, 200),
    sequence: raw.sequence === true,
  }
  const lead = leadOf(caller, leadId)
  const template = noAi()
  const cost = template ? 0 : COSTS.per_draft * (request.sequence ? 2 : 1)
  const balance = balanceOf(caller.orgId)
  if (cost > balance) throw new MockError(402, 'insufficient_credits', `Not enough credits: this draft costs ${cost} and the balance is ${balance}.`, undefined, undefined, { balance, needed: cost })

  const facts = [
    lead.category ? `A ${lead.category.replace(/_/g, ' ')}` : null,
    lead.locality ? `In ${lead.locality}` : null,
    lead.website ? `Has its own website` : null,
    lead.emails.length > 0 ? `Lists ${lead.emails.length === 1 ? 'an email' : `${lead.emails.length} emails`} on its site` : null,
  ].filter((fact): fact is string => fact !== null)
  const sender = request.sender_name ?? null
  const signature = [sender, request.sender_company].filter(Boolean).join(', ')
  const pitch = request.offer ?? 'I work with businesses like yours nearby and thought it was worth a short hello.'
  const body = `Hello ${lead.name} team,\n\nI came across ${lead.name}${lead.locality ? ` in ${lead.locality}` : ''} and wanted to reach out. ${pitch}\n\nWould a ten-minute call next week be useful?\n\n${signature || '[Your name]'}`
  const subject = template ? `A question for ${lead.name}` : `${lead.name}${lead.locality ? ` in ${lead.locality}` : ''}: a quick idea`
  const sequence = request.sequence
    ? [3, 7].map((days, index) => {
        const next = index === 0 ? `Just bringing this back to the top of your inbox. ${pitch}` : `Last note from me: if the timing is wrong, no reply is needed.`
        const text = `Hello again,\n\n${next}\n\n${signature || '[Your name]'}`
        return { step: index + 2, delay_days: days, subject: `Re: ${subject}`, body: text, gate: gate(text, sender) }
      })
    : []

  adjustBalance(caller.orgId, -cost)
  return {
    lead_id: lead.id,
    subject,
    body,
    facts_used: template ? [] : facts,
    gate: gate(body, sender),
    generated_by: template ? 'template' : 'model',
    model: template ? null : MODEL,
    sequence,
    credits_charged: cost,
  }
}
