'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import { CopyButton } from '@/components/osui/copy-button'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { useResetLink } from '@/lib/client/queries/admin'
import type { AdminUser, ResetLink } from '@/lib/types/api'
import { problemOf } from './problem'
import { Refusal } from './said'
import { useLast } from './use-last'

/* The link lives in this component's state and nowhere else: closing the dialog unmounts it. */
function ResetLinkSteps({ user, onClose }: { user: AdminUser; onClose: () => void }) {
  const create = useResetLink()
  const [link, setLink] = useState<ResetLink | null>(null)
  return (
    <>
      <DialogHeader>
        <DialogTitle>{link ? 'Password-reset link' : 'Create a password-reset link?'}</DialogTitle>
        <DialogDescription>
          {link
            ? 'It works once, for one hour. It is shown only now: send it over a channel you trust.'
            : `For ${user.email}. Any earlier link stops working, and using the link marks the email as verified.`}
        </DialogDescription>
      </DialogHeader>
      {link || create.error ? (
        <DialogBody className="space-y-4">
          {link ? (
            <div className="flex flex-wrap items-end gap-3">
              <Input label="Link" readOnly value={link.url} onFocus={(event) => event.currentTarget.select()} containerClassName="min-w-0 flex-1" inputClassName="font-mono" />
              <CopyButton value={link.url} label="Copy link" />
            </div>
          ) : null}
          <Refusal problem={create.error ? problemOf(create.error) : null} />
        </DialogBody>
      ) : null}
      <DialogFooter>
        {link ? (
          <Button onClick={onClose}>Done</Button>
        ) : (
          <>
            <Button variant="outline" onClick={onClose}>Cancel</Button>
            <Button loading={create.isPending} onClick={() => create.mutate(user.id, { onSuccess: setLink })}>
              Create link
            </Button>
          </>
        )}
      </DialogFooter>
    </>
  )
}

/** Confirm, then show the one-time link once, with a button that copies it. */
export function ResetLinkDialog({ user, onClose }: { user: AdminUser | null; onClose: () => void }) {
  const shown = useLast(user)
  return (
    <Dialog open={user !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className={PILLS} variant="form" accessibilityTitle="Password-reset link">{shown ? <ResetLinkSteps key={shown.id} user={shown} onClose={onClose} /> : null}</DialogContent>
    </Dialog>
  )
}
