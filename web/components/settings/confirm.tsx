'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import { Button } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { Problem } from './section'

interface ConfirmProps {
  open: boolean
  onClose: () => void
  title: string
  /** What will happen, in plain sentences. */
  children?: React.ReactNode
  confirmLabel: string
  destructive?: boolean
  /** The exact text the person must type first (an organisation's name). */
  typed?: string
  typedLabel?: string
  /** Ask for the current password: always for some actions, or after the API asked for it. */
  password?: boolean
  pending?: boolean
  problem?: string | null
  onConfirm: (answer: { password: string }) => void
}

/** A confirmation that can also ask for typed proof and the password. It stays open until told to close. */
export function Confirm({ open, onClose, title, children, confirmLabel, destructive, typed, typedLabel, password, pending, problem, onConfirm }: ConfirmProps) {
  const [text, setText] = useState('')
  const [secret, setSecret] = useState('')

  // Each opening starts empty: a password is never kept past the dialog.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    setText('')
    setSecret('')
  }

  const ready = (!typed || text.trim() === typed) && (!password || secret.length > 0)

  return (
    <Dialog open={open} onOpenChange={(next) => !next && !pending && onClose()}>
      <DialogContent className={PILLS} variant="form" showClose={false}>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            if (ready && !pending) onConfirm({ password: secret })
          }}
        >
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            {children ? <DialogDescription render={<div />}>{children}</DialogDescription> : null}
          </DialogHeader>
          {typed || password || problem ? (
            <DialogBody className="space-y-4">
              {typed ? (
                <Input label={typedLabel ?? `Type ${typed} to confirm`} value={text} onChange={(event) => setText(event.target.value)} autoComplete="off" spellCheck={false} />
              ) : null}
              {password ? (
                <Input label="Your password" type="password" value={secret} onChange={(event) => setSecret(event.target.value)} autoComplete="current-password" />
              ) : null}
              <Problem>{problem}</Problem>
            </DialogBody>
          ) : null}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>
              Cancel
            </Button>
            <Button type="submit" variant={destructive ? 'destructive' : 'default'} disabled={!ready} loading={pending}>
              {confirmLabel}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
