'use client'

import { PILLS } from '@/components/settings/look'
import { useState } from 'react'
import { Problem } from '@/components/settings/section'
import { Button } from '@/components/wensity/button'
import { Checkbox } from '@/components/wensity/checkbox'
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/wensity/dialog'
import { Input } from '@/components/wensity/input'
import { useCreateConnection, useUpdateConnection } from '@/lib/client/queries/integrations'
import { connectProblemWords, toolName } from '@/lib/integrations'
import type { Connection } from '@/lib/types/integrations'

interface Props {
  provider: string
  /** Set to give an existing connection a new URL; left out to make a new connection. */
  connection?: Connection
  onClose: () => void
}

function secretOf(url: string, header: string, token: string): Record<string, string> {
  const secret: Record<string, string> = { webhook_url: url.trim() }
  if (token.trim()) secret.auth_token = token.trim()
  if (header.trim() && token.trim()) secret.auth_header = header.trim()
  return secret
}

/* The words for a Clay table, and for a generic signed webhook (Zapier, n8n, Make, your own). */
function wordsFor(provider: string, tool: string) {
  if (provider === 'webhook')
    return {
      label: 'Webhook',
      title: 'Add a webhook',
      intro: 'Paste the URL each business should be posted to: a Zapier Catch Hook, an n8n Webhook node, a Make custom webhook, or a service of your own. It must start with https://.',
      urlHint: 'Stored encrypted and never shown again.',
      headerLabel: 'Also send the secret in a header (optional)',
      headerHint: 'For a receiver that checks a fixed header, such as n8n Header Auth: the header name.',
      tokenLabel: 'Signing secret (optional)',
      tokenHint: 'With it, every request carries X-Prospektor-Signature, an HMAC-SHA256 your receiver can check.',
      test: 'Posts one sample business marked "test": true, so you can see it arrive. Without it, only the address is checked.',
    }
  return {
    label: `${tool} table`,
    title: `Connect a ${tool} table`,
    intro: `Paste the webhook URL of the ${tool} table these should go to. In ${tool}, add a source of type Webhook to the table and copy its URL. Your ${tool} plan must include webhooks.`,
    urlHint: `Anyone with this URL can add rows to the table, so it is stored encrypted and never shown again. Give Prospektor a webhook of its own: ${tool} accepts a limited number of rows on each one.`,
    headerLabel: 'Auth header name (optional)',
    headerHint: `Only if you switched on an auth token in ${tool}: the header name as ${tool} shows it.`,
    tokenLabel: 'Auth token (optional)',
    tokenHint: undefined,
    test: `Posts one row labelled "Prospektor test row" so you can see it arrive and the columns appear. It uses one of the rows this webhook accepts. Without it, only the address is checked.`,
  }
}

/** Connect a table or a webhook by pasting its URL, or give a connection a new one. */
export function ConnectWebhook({ provider, connection, onClose }: Props) {
  const tool = toolName(provider)
  const words = wordsFor(provider, tool)
  // A signing secret stands alone; a header name needs the secret it carries.
  const signed = provider === 'webhook'
  const create = useCreateConnection()
  const update = useUpdateConnection(connection?.id ?? '')
  const [label, setLabel] = useState(connection?.label ?? words.label)
  const [url, setUrl] = useState('')
  const [header, setHeader] = useState('')
  const [token, setToken] = useState('')
  const [sendTest, setSendTest] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)

  const pending = create.isPending || update.isPending
  const tokenHalf = signed ? Boolean(header.trim()) && !token.trim() : Boolean(header.trim()) !== Boolean(token.trim())
  const ready = url.trim().startsWith('https://') && label.trim().length > 0 && !tokenHalf
  const onError = (error: unknown) => setProblem(connectProblemWords(error, provider))

  function submit() {
    if (!ready || pending) return
    setProblem(null)
    const secret = secretOf(url, header, token)
    if (connection) update.mutate({ secret }, { onSuccess: onClose, onError })
    else create.mutate({ provider, label: label.trim(), secret, send_test: sendTest }, { onSuccess: onClose, onError })
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !pending && onClose()}>
      <DialogContent className={PILLS} variant="form" showClose={false}>
        <form
          onSubmit={(event) => {
            event.preventDefault()
            submit()
          }}
        >
          <DialogHeader>
            <DialogTitle>{connection ? `Paste a new ${signed ? '' : `${tool} `}webhook URL` : words.title}</DialogTitle>
            <DialogDescription>
              {connection
                ? `Sends that were waiting carry on to the new URL, and its count of rows starts again. Businesses already sent are not sent twice.`
                : words.intro}
            </DialogDescription>
          </DialogHeader>
          <DialogBody className="space-y-4">
            {connection ? null : <Input label="Name" value={label} onChange={(event) => setLabel(event.target.value)} maxLength={120} autoComplete="off" hint="Only used in Prospektor." />}
            <Input
              label="Webhook URL"
              type="url"
              inputMode="url"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="https://"
              autoComplete="off"
              spellCheck={false}
              autoFocus
              hint={words.urlHint}
            />
            <div className="grid gap-4 sm:grid-cols-2">
              <Input
                label={words.headerLabel}
                value={header}
                onChange={(event) => setHeader(event.target.value)}
                autoComplete="off"
                spellCheck={false}
                hint={words.headerHint}
              />
              <Input
                label={words.tokenLabel}
                type="password"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                autoComplete="off"
                hint={words.tokenHint}
                error={tokenHalf ? (signed ? 'A header name needs the secret it carries.' : 'Give the header name and the token together, or neither.') : undefined}
              />
            </div>
            {connection ? null : (
              <Checkbox
                checked={sendTest}
                onCheckedChange={setSendTest}
                label={signed ? 'Post a test business' : 'Send a test row'}
                description={words.test}
              />
            )}
            <Problem>{problem}</Problem>
          </DialogBody>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={pending}>
              Cancel
            </Button>
            <Button type="submit" disabled={!ready} loading={pending}>
              {connection ? 'Save the new URL' : sendTest ? (signed ? 'Post the test and connect' : 'Send the test row and connect') : 'Connect'}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
