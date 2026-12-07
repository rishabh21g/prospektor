'use client'

import { PILLS } from '@/components/settings/look'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { useSetUserDisabled } from '@/lib/client/queries/admin'
import type { AdminUser } from '@/lib/types/api'
import { problemOf } from './problem'
import { Refusal } from './said'
import { useLast } from './use-last'

function DisableSteps({ user, onClose }: { user: AdminUser; onClose: () => void }) {
  const disable = useSetUserDisabled()
  return (
    <>
      <DialogHeader>
        <DialogTitle>Disable this user?</DialogTitle>
        <DialogDescription>
          {user.email} will be signed out everywhere and cannot sign in until you enable the account again. Their organisations and data stay as they are.
        </DialogDescription>
      </DialogHeader>
      {disable.error ? (
        <DialogBody>
          <Refusal problem={problemOf(disable.error)} />
        </DialogBody>
      ) : null}
      <DialogFooter>
        <Button variant="outline" onClick={onClose}>Cancel</Button>
        <Button variant="destructive" loading={disable.isPending} onClick={() => disable.mutate({ id: user.id, disabled: true }, { onSuccess: onClose })}>
          Disable user
        </Button>
      </DialogFooter>
    </>
  )
}

/** Disabling signs the person out everywhere, so it is asked twice. Enabling is one click, in the table. */
export function DisableDialog({ user, onClose }: { user: AdminUser | null; onClose: () => void }) {
  const shown = useLast(user)
  return (
    <Dialog open={user !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={PILLS} variant="confirmation" accessibilityTitle="Disable this user?">{shown ? <DisableSteps key={shown.id} user={shown} onClose={onClose} /> : null}</DialogContent>
    </Dialog>
  )
}
