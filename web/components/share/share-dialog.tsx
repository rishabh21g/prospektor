'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import { FacebookLogo, LinkedinLogo, WhatsappLogo, XLogo, Envelope, ShareNetwork, type Icon } from '@phosphor-icons/react'
import { CopyButton } from '@/components/osui/copy-button'
import { Button, buttonVariants } from '@/components/wensity/button'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { RadioGroup, RadioOption } from '@/components/wensity/radio-group'
import { Skeleton } from '@/components/wensity/skeleton'
import { useToastManager } from '@/components/wensity/toast'
import { ApiError } from '@/lib/api-error'
import { useCreateShareLink, useRevokeShareLink, useShareLinks } from '@/lib/client/queries/share'
import { day } from '@/lib/format'
import { reasonWords } from '@/lib/settings'
import { DEFAULT_EXPIRY_DAYS, EXPIRY_CHOICES, shareChannels, TITLE_MAX, type ShareChannel } from '@/lib/share'
import type { ShareLink, ShareLinkCreated, ShareTarget } from '@/lib/types/share'

const CHANNEL_ICONS: Record<ShareChannel['id'], Icon> = {
  whatsapp: WhatsappLogo,
  x: XLogo,
  linkedin: LinkedinLogo,
  facebook: FacebookLogo,
  email: Envelope,
}

function createProblem(error: unknown): string {
  if (error instanceof ApiError && error.code === 'email_not_verified') return 'Confirm your email before sharing. The link is in your inbox.'
  if (error instanceof ApiError && error.code === 'search_not_ready') return 'This search has no finished results to share yet.'
  if (error instanceof ApiError && error.fields.title) return 'Give the page a heading of up to 120 characters.'
  return reasonWords(error)
}

/** The new link, once: its address, a copy button, and one plain address per service to send it with. */
function Fresh({ link }: { link: ShareLinkCreated }) {
  const toasts = useToastManager()
  const canShare = typeof navigator !== 'undefined' && typeof navigator.share === 'function'

  async function shareSheet() {
    try {
      await navigator.share({ title: link.title, url: link.url })
    } catch (error) {
      // Closing the sheet is not a failure.
      if (!(error instanceof DOMException && error.name === 'AbortError')) toasts.add({ type: 'error', title: 'This device could not open its share sheet.', description: 'Copy the link instead.' })
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex items-end gap-2">
        <Input label="Link" value={link.url} readOnly onFocus={(event) => event.currentTarget.select()} containerClassName="min-w-0 flex-1" inputClassName="font-mono" data-testid="share-link-url" />
        <CopyButton value={link.url} label="Copy link" />
      </div>
      <p className="type-hint text-ink-2">This address is shown once. Copy or send it now; it opens until {day(link.expires_at)}.</p>
      <div>
        <p className="type-strong mb-2 text-ink">Send it with</p>
        <ul className="flex flex-wrap gap-2">
          {shareChannels(link.url, link.title).map((channel) => {
            const ChannelIcon = CHANNEL_ICONS[channel.id]
            return (
              <li key={channel.id}>
                <a href={channel.href} target="_blank" rel="noopener noreferrer" className={buttonVariants({ variant: 'outline', size: 'sm' })}>
                  <ChannelIcon aria-hidden="true" />
                  {channel.label}
                </a>
              </li>
            )
          })}
          {canShare ? (
            <li>
              <Button variant="outline" size="sm" onClick={shareSheet}>
                <ShareNetwork aria-hidden="true" />
                More
              </Button>
            </li>
          ) : null}
        </ul>
      </div>
    </div>
  )
}

function OpenLinks({ links, loading, failed, busyId, onRevoke }: { links: ShareLink[]; loading: boolean; failed: boolean; busyId: string | null; onRevoke: (link: ShareLink) => void }) {
  return (
    <section aria-label="Links that still open" className="border-t border-line pt-4">
      <h3 className="type-strong text-ink">Links that still open</h3>
      {loading ? (
        <Skeleton className="mt-3 h-9 w-full" aria-hidden="true" />
      ) : failed ? (
        <p className="mt-2 text-ink-2">The links could not be listed. Close this and open it again.</p>
      ) : links.length === 0 ? (
        <p className="mt-2 text-ink-2">No link to these results is open.</p>
      ) : (
        <ul className="mt-1 divide-y divide-line">
          {links.map((link) => (
            <li key={link.id} className="flex items-center gap-3 py-2">
              <div className="min-w-0 flex-1">
                <span className="block truncate text-ink">{link.title}</span>
                <span className="type-hint block text-ink-2">
                  Made {day(link.created_at)}, ends {day(link.expires_at)}
                </span>
              </div>
              <Button variant="ghost" size="sm" loading={busyId === link.id} onClick={() => onRevoke(link)}>
                Revoke
              </Button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

interface ShareDialogProps {
  target: ShareTarget
  /** The heading proposed for the public page; the member may change it. */
  title: string
  open: boolean
  onClose: () => void
}

/** Make a link to a search's results or a list, send it, and revoke the ones that still open. The address lives in this dialog's state only. */
export function ShareDialog({ target, title, open, onClose }: ShareDialogProps) {
  const toasts = useToastManager()
  const links = useShareLinks(target, open)
  const create = useCreateShareLink(target)
  const revoke = useRevokeShareLink(target)
  const [heading, setHeading] = useState(title)
  const [days, setDays] = useState(String(DEFAULT_EXPIRY_DAYS))
  const [fresh, setFresh] = useState<ShareLinkCreated | null>(null)

  function close() {
    setHeading(title)
    setDays(String(DEFAULT_EXPIRY_DAYS))
    setFresh(null)
    create.reset()
    onClose()
  }

  function submit() {
    create.mutate(
      { title: heading.trim() || undefined, expires_in_days: Number(days) },
      {
        onSuccess: (created) => {
          setFresh(created)
          // The mutation result would otherwise keep a second copy of the address.
          create.reset()
        },
      },
    )
  }

  function revokeLink(link: ShareLink) {
    revoke.mutate(link.id, {
      onSuccess: () => {
        if (fresh?.id === link.id) setFresh(null)
        toasts.add({ type: 'success', title: 'Link revoked.', description: 'Its address no longer opens anything.' })
      },
      onError: (error) => toasts.add({ type: 'error', title: 'The link was not revoked.', description: reasonWords(error) }),
    })
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && !create.isPending && close()}>
      <DialogContent className={PILLS} variant="form">
        <form
          onSubmit={(event) => {
            event.preventDefault()
            if (fresh === null && !create.isPending) submit()
          }}
        >
          <DialogHeader>
            <DialogTitle>{fresh ? 'Your link is ready' : 'Share these results'}</DialogTitle>
            <DialogDescription>Anyone with the link can read the list until it ends. They do not need an account.</DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-5">
            {fresh ? (
              <Fresh link={fresh} />
            ) : (
              <div className="space-y-4">
                <Input label="Heading" value={heading} onChange={(event) => setHeading(event.target.value)} maxLength={TITLE_MAX} hint="The line a reader sees above the list." autoComplete="off" />
                <RadioGroup label="Ends after" value={days} onValueChange={(value) => setDays(String(value))} radioSize="sm" orientation="horizontal">
                  {EXPIRY_CHOICES.map((choice) => (
                    <RadioOption key={choice.days} value={String(choice.days)} label={choice.label} />
                  ))}
                </RadioGroup>
                <p className="type-hint text-ink-2">
                  A reader sees each business’s name, category, address, website, phones and emails. Scores, openers and where a value came from are not shown. Anything on your suppression list, personal-looking emails, and details that
                  came from your own Google Places key are left out, so the page can be shorter than this table.
                </p>
                {create.isError ? (
                  <p role="alert" className="text-danger">
                    {createProblem(create.error)}
                  </p>
                ) : null}
              </div>
            )}
            <OpenLinks links={links.data ?? []} loading={links.isPending} failed={links.isError} busyId={revoke.isPending ? (revoke.variables ?? null) : null} onRevoke={revokeLink} />
          </DialogBody>
          <DialogFooter>
            {fresh ? (
              <>
                <Button type="button" variant="outline" onClick={() => setFresh(null)}>
                  Make another link
                </Button>
                <Button type="button" onClick={close}>
                  Done
                </Button>
              </>
            ) : (
              <>
                <Button type="button" variant="outline" onClick={close} disabled={create.isPending}>
                  Close
                </Button>
                <Button type="submit" loading={create.isPending}>
                  Create link
                </Button>
              </>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
