import type { Metadata } from 'next'
import { notFound } from 'next/navigation'
import { PageBody, PageHeader } from '@/components/shell/page-header'
import { Empty, NewSearchButton } from '@/components/shell/states'

/* PLACEHOLDER, TO BE REPLACED. Holds the shell's destinations until their screens are built:
   a real page.tsx at the same path takes precedence over this catch-all, so each screen
   replaces its entry by existing. Delete this file when the table below is empty. */
const PENDING: Record<string, { title: string; says: string; newSearch?: boolean }> = {
  'lists': { title: 'Lists', says: 'A list is a set of businesses you have picked. Lists are being built; until then, download what you pick from any search.', newSearch: true },
}

type Props = { params: Promise<{ rest: string[] }> }

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const pending = PENDING[(await params).rest.join('/')]
  return pending ? { title: pending.title } : {}
}

export default async function PendingPage({ params }: Props) {
  const pending = PENDING[(await params).rest.join('/')]
  if (!pending) notFound()
  return (
    <>
      <PageHeader title={pending.title} />
      <PageBody>
        <Empty says={pending.says} action={pending.newSearch ? <NewSearchButton /> : undefined} />
      </PageBody>
    </>
  )
}
