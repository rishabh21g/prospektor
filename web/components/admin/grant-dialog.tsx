'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { useGrantCredits } from '@/lib/client/queries/admin'
import { credits } from '@/lib/format'
import type { AdminOrg } from '@/lib/types/api'
import { problemOf } from './problem'
import { Refusal } from './said'
import { useLast } from './use-last'
import { parseAmount, REASON_MAX, REASON_MIN, reasonFits } from './words'

/* The form's state lives here, so closing the dialog, which unmounts this, clears it. */
function GrantSteps({ org, onClose }: { org: AdminOrg; onClose: () => void }) {
  const grant = useGrantCredits()
  const [amountText, setAmountText] = useState('')
  const [reason, setReason] = useState('')
  const [confirming, setConfirming] = useState(false)
  const [touched, setTouched] = useState(false)

  const amount = parseAmount(amountText)
  const why = reason.trim()
  const reasonOk = reasonFits(reason)
  const refused = grant.error ? problemOf(grant.error) : null

  function review(event: React.FormEvent) {
    event.preventDefault()
    setTouched(true)
    grant.reset()
    if (amount !== null && reasonOk) setConfirming(true)
  }

  function send() {
    if (amount === null) return
    // A refusal goes back to the form, where the field it names is.
    grant.mutate({ orgId: org.id, amount, reason: why }, { onSuccess: onClose, onError: () => setConfirming(false) })
  }

  if (confirming && amount !== null) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>
            Grant {credits(amount)} to {org.name}?
          </DialogTitle>
          <DialogDescription>
            The balance goes from {credits(org.balance)} to {credits(org.balance + amount)}. The grant is recorded in their ledger and audit log with your account and this reason. It cannot be undone from here.
          </DialogDescription>
        </DialogHeader>
        <DialogBody>
          <p className="text-ink-2">
            Reason: <span className="text-ink">{why}</span>
          </p>
        </DialogBody>
        <DialogFooter>
          <Button variant="outline" disabled={grant.isPending} onClick={() => setConfirming(false)}>Back</Button>
          <Button loading={grant.isPending} onClick={send}>Grant {credits(amount)}</Button>
        </DialogFooter>
      </>
    )
  }

  return (
    <form onSubmit={review} noValidate>
      <DialogHeader>
        <DialogTitle>Grant credits</DialogTitle>
        <DialogDescription>
          To {org.name}, which has {credits(org.balance)} to spend.
        </DialogDescription>
      </DialogHeader>
      <DialogBody className="space-y-4">
        <Input
          label="Credits"
          inputMode="numeric"
          autoComplete="off"
          value={amountText}
          onChange={(event) => setAmountText(event.target.value)}
          error={refused?.fields.amount ?? (touched && amount === null ? 'Enter a whole number above zero.' : undefined)}
          fullWidth
        />
        <Input
          label="Reason"
          hint="Recorded on the ledger entry, where the organisation can read it."
          autoComplete="off"
          maxLength={REASON_MAX}
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          error={refused?.fields.reason ?? (touched && !reasonOk ? `Say why, in at least ${REASON_MIN} characters.` : undefined)}
          fullWidth
        />
        <Refusal problem={refused && Object.keys(refused.fields).length === 0 ? refused : null} />
      </DialogBody>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>Cancel</Button>
        <Button type="submit">Review</Button>
      </DialogFooter>
    </form>
  )
}

/** Amount and reason, then a second step that says exactly what will happen, then the grant. */
export function GrantDialog({ org, onClose }: { org: AdminOrg | null; onClose: () => void }) {
  const shown = useLast(org)
  return (
    <Dialog open={org !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={PILLS} variant="form" accessibilityTitle="Grant credits">{shown ? <GrantSteps key={shown.id} org={shown} onClose={onClose} /> : null}</DialogContent>
    </Dialog>
  )
}
