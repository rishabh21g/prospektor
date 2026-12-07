'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Button } from '@/components/wensity/button'
import { DialogConfirmation } from '@/components/wensity/dialog'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { bulkLeads } from '@/lib/client/resources'
import type { LeadDetail as LeadDetailData } from '@/lib/types/api'
import { LeadDetail } from './lead-detail'
import { SendDialog, type SendTarget } from './send-dialog'

/** The lead as a page of its own, for links shared outside a table. Same content as the sheet. */
export function LeadPage({ lead }: { lead: LeadDetailData }) {
  const router = useRouter()
  const toasts = useToastManager()
  const [send, setSend] = useState<SendTarget | null>(null)
  const [leaving, setLeaving] = useState(false)
  const [busy, setBusy] = useState(false)

  async function leaveOut() {
    if (busy) return
    setBusy(true)
    try {
      await bulkLeads({ action: 'suppress', selection: { ids: [lead.id] }, reason: 'Left out from a search' }, crypto.randomUUID())
      toasts.add({ title: '1 business left out.', type: 'success' })
      router.push(`/app/searches/${lead.search_id}`)
    } catch (error) {
      toasts.add({ title: 'Nothing was left out.', description: error instanceof ApiError ? error.message : UNREACHABLE_MESSAGE, type: 'error' })
      setBusy(false)
    }
  }

  return (
    <>
      <LeadDetail
        lead={lead}
        loading={false}
        actions={
          <>
            <Button size="sm" onClick={() => setSend({ selection: { ids: [lead.id] }, count: 1 })}>Send</Button>
            <Button size="sm" variant="outline" loading={busy} onClick={() => setLeaving(true)}>Leave out</Button>
          </>
        }
      />
      <SendDialog target={send} onClose={() => setSend(null)} />
      <DialogConfirmation
        open={leaving}
        onOpenChange={setLeaving}
        title="Leave out this business from now on?"
        description="It will not appear in future searches, downloads or sends. Only an admin can bring it back, from the suppression list."
        confirmLabel="Leave out"
        onConfirm={leaveOut}
      />
    </>
  )
}
