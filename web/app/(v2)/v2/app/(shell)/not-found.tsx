import { LinkButton } from '@/components/shell/link-button'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Empty } from '@/components/shell/states'

/* Inside the shell. Another organisation's record looks the same as a missing one, by design of the API. */
export default function NotFound() {
  return (
    <>
      <PageHeader eyebrow="404" title="Not found" />
      <PageBody>
        <Empty says="There is nothing at this address." action={<LinkButton href="/app">Go to Home</LinkButton>} />
      </PageBody>
    </>
  )
}
