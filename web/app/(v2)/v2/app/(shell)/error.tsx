'use client'

import { PageBody, PageHeader } from '@/components/shell/page-header'
import { LoadError } from '@/components/shell/states'
import { Button } from '@/components/wensity/button'

/* Only the content area failed; the shell and its navigation keep working. */
export default function ShellError({ error, retry }: { error: Error & { digest?: string }; retry: () => void }) {
  return (
    <>
      <PageHeader eyebrow="Error" title="Something went wrong" />
      <PageBody>
        <LoadError
          message="This page could not be loaded."
          requestId={error.digest}
          action={<Button onClick={() => retry()} className="rounded-full">Try again</Button>}
        />
      </PageBody>
    </>
  )
}
