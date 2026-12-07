'use client'

import { useState } from 'react'
import { IconKey, IconLock, IconServer } from '@tabler/icons-react'
import { DotPattern } from '@/components/ui/dot-pattern'
import { Alert } from '@/components/wensity/alert'
import { Input } from '@/components/wensity/input'
import { ThemeToggle } from '@/components/theme-toggle'
import { Wordmark } from '@/components/wordmark'
import { ApiError, DEFAULT_BASE_URL, createApi, normaliseBaseUrl } from '@/lib/app/api'
import { PrimaryButton } from './bits'
import { useSession } from './session'

function explain(error: ApiError): string {
  if (error.status === 401) return 'The API rejected this key. Check it was pasted whole; a revoked key has to be replaced by your operator.'
  if (error.status === 0) return error.message
  if (error.status === 404) return 'That address answered, but it is not a Prospektor API (no /me endpoint).'
  return error.message
}

interface ConnectProps {
  /** Why the stored key stopped working, when it did. */
  notice?: string
  initialBaseUrl?: string
}

export function Connect({ notice, initialBaseUrl }: ConnectProps) {
  const { connect } = useSession()
  const [key, setKey] = useState('')
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl ?? DEFAULT_BASE_URL)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    const session = { key: key.trim(), baseUrl: normaliseBaseUrl(baseUrl) || DEFAULT_BASE_URL }
    if (!session.key) {
      setError('Paste your API key first.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await createApi(session).me()
      connect(session)
    } catch (caught) {
      setError(caught instanceof ApiError ? explain(caught) : 'Something went wrong while checking the key.')
      setBusy(false)
    }
  }

  return (
    <div className="relative isolate flex min-h-dvh flex-col overflow-x-clip">
      <DotPattern
        aria-hidden="true"
        width={22}
        height={22}
        cr={1.1}
        className="-z-10 h-[30rem] text-text-2/60 [mask-image:radial-gradient(42rem_22rem_at_50%_0%,black,transparent)]"
      />
      <header className="mx-auto flex h-14 w-full max-w-[88rem] items-center justify-between px-4 sm:px-6">
        {/* eslint-disable-next-line @next/next/no-html-link-for-pages -- the landing page is a full document load away from the app */}
        <a href="/" aria-label="Prospektor home" className="rounded-md">
          <Wordmark />
        </a>
        <ThemeToggle />
      </header>

      <main id="main" className="mx-auto w-full max-w-md flex-1 px-4 pb-16 pt-8 sm:pt-16">
        <h1 className="heading text-[1.75rem] font-semibold text-text-0">Connect your API key</h1>
        <p className="mt-2 text-sm leading-relaxed text-text-1">
          There is no sign-in yet. Your key identifies your organisation and spends its credits, so treat it like a password.
        </p>

        {notice ? <Alert variant="warning" className="mt-5 shadow-none" description={notice} /> : null}

        <form onSubmit={submit} className="mt-6 space-y-4 rounded-lg border border-line bg-card p-4 sm:p-5" noValidate>
          <Input
            label="API key"
            name="key"
            type="password"
            autoComplete="off"
            spellCheck={false}
            placeholder="pk_live_..."
            leftIcon={<IconKey />}
            value={key}
            onChange={(event) => setKey(event.target.value)}
            inputClassName="readout"
            autoFocus
          />
          <Input
            label="API address"
            name="baseUrl"
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            leftIcon={<IconServer />}
            value={baseUrl}
            onChange={(event) => setBaseUrl(event.target.value)}
            inputClassName="readout"
            hint="Where the Prospektor API is running. Leave the default for a server on this machine."
          />

          {error ? <Alert variant="error" density="compact" className="shadow-none" description={error} /> : null}

          <PrimaryButton type="submit" size="lg" loading={busy} className="w-full">
            {busy ? 'Checking key' : 'Connect'}
          </PrimaryButton>
        </form>

        <p className="mt-4 flex gap-2.5 text-[13px] leading-relaxed text-text-1">
          <IconLock aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-text-2" stroke={1.7} />
          <span>
            The key is stored in this browser (local storage) until you disconnect, and is sent only to the API address above. Anyone
            using this browser profile can use it, so do not connect on a shared computer.
          </span>
        </p>
      </main>
    </div>
  )
}
