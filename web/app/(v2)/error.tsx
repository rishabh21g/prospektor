'use client'

import { LoadError } from '@/components/shell/states'
import { Wordmark } from '@/components/shell/wordmark'
import { Button } from '@/components/wensity/button'
import { UNREACHABLE_MESSAGE } from '@/lib/api-error'

/* Reached when the app layout cannot read the session, which in practice means the
   backend is down. Server errors arrive without their message, so this says the likely cause. */
export default function V2Error({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  return (
    <div className="mx-auto min-h-dvh w-full max-w-[80rem] px-4 sm:px-6">
      <main id="main" className="max-w-[400px] pt-[10vh] sm:pt-[20vh] lg:ml-[8.333%]">
        <Wordmark />
        <div className="mt-12">
          <LoadError message={UNREACHABLE_MESSAGE} requestId={error.digest} action={<Button onClick={() => retry()}>Try again</Button>} />
        </div>
      </main>
    </div>
  )
}
