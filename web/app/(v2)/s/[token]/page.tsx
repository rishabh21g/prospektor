import type { Metadata } from 'next'
import { SharedPage } from '@/components/share/shared-page'

/* The page a share link opens: public, outside the
   dashboard and its session check, never indexed. Its HTML holds no business data: the browser
   asks the API with the token, so a link preview fetched by a chat app shows only this title. */
export const metadata: Metadata = {
  title: 'Shared list',
  robots: { index: false, follow: false, nocache: true, noarchive: true },
  referrer: 'no-referrer',
}

type Props = { params: Promise<{ token: string }> }

export default async function SharedListPage({ params }: Props) {
  const { token } = await params
  return <SharedPage token={token} />
}
