'use client'

import Link from 'next/link'
import { Wordmark } from '@/components/shell/wordmark'
import { Button } from '@/components/wensity/button'
import { SkeletonTable } from '@/components/wensity/skeleton'
import { Eyebrow, PILLS, TABLE_CARD, TITLE, Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/settings/look'
import { ApiError, UNREACHABLE_MESSAGE } from '@/lib/api-error'
import { useSharedResults } from '@/lib/client/queries/share'
import { businesses, day } from '@/lib/format'
import { addressLine, safeWebsite, websiteLabel } from '@/lib/share'
import type { SharedBusiness } from '@/lib/types/share'

const link = 'rounded-sm underline decoration-line-control underline-offset-4 transition-colors duration-(--dur-quick) hover:decoration-ink'
const humanise = (category: string) => category.replace(/[_-]+/g, ' ')

function Website({ website }: { website?: string | null }) {
  const href = safeWebsite(website)
  if (!href) return null
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" referrerPolicy="no-referrer" className={link}>
      {websiteLabel(href)}
    </a>
  )
}

function Values({ values, scheme }: { values: string[]; scheme: 'tel' | 'mailto' }) {
  return (
    <ul className="space-y-0.5">
      {values.map((value) => (
        <li key={value}>
          <a href={`${scheme}:${value}`} className={scheme === 'tel' ? `${link} tabular font-mono text-[0.75rem]` : link}>
            {value}
          </a>
        </li>
      ))}
    </ul>
  )
}

function Row({ business }: { business: SharedBusiness }) {
  const address = addressLine(business)
  return (
    <TableRow>
      <TableCell className="align-top">
        <span className="type-strong block text-ink">{business.name}</span>
        {business.category ? <span className="type-hint block text-ink-2">{humanise(business.category)}</span> : null}
        {/* On a phone the other columns fold under the name. */}
        <div className="mt-1 space-y-1 text-ink-2 md:hidden">
          {address ? <p>{address}</p> : null}
          <Website website={business.website} />
          <Values values={business.phones} scheme="tel" />
          <Values values={business.emails} scheme="mailto" />
        </div>
      </TableCell>
      <TableCell className="align-top text-ink-2 max-md:hidden">{address}</TableCell>
      <TableCell className="align-top max-md:hidden">
        <Website website={business.website} />
      </TableCell>
      <TableCell className="align-top max-md:hidden">
        <Values values={business.phones} scheme="tel" />
      </TableCell>
      <TableCell className="align-top max-md:hidden">
        <Values values={business.emails} scheme="mailto" />
      </TableCell>
    </TableRow>
  )
}

function Unavailable({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const gone = error instanceof ApiError && error.status === 404
  const busy = error instanceof ApiError && error.status === 429
  return (
    <div role="alert" className="max-w-[35rem] space-y-4 pt-10">
      <h1 className={TITLE}>{gone ? 'This link does not open anything' : 'The list could not be loaded'}</h1>
      <p className="text-ink-2">
        {gone
          ? 'It may have ended or been withdrawn by the person who shared it. Ask them for a new link.'
          : busy
            ? 'Too many requests from this network. Wait a minute and try again.'
            : error instanceof ApiError
              ? error.message
              : UNREACHABLE_MESSAGE}
      </p>
      {gone ? null : (
        <Button variant="outline" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  )
}

/** The read-only page a share link opens: no account,
    no dashboard, and only what the API's public shape holds. */
export function SharedPage({ token }: { token: string }) {
  const results = useSharedResults(token)
  const pages = results.data?.pages ?? []
  const rows = pages.flatMap((page) => page.data)
  const first = pages[0]

  return (
    <div className={`mx-auto w-full max-w-[80rem] px-4 pb-24 sm:px-6 ${PILLS}`}>
      <header className="flex h-[4.5rem] items-center border-b border-line">
        <Link href="/" aria-label="Prospektor, home" className="rounded-sm">
          <Wordmark />
        </Link>
      </header>
      <main id="main" className="text-sm leading-6">
        {results.isPending ? (
          <div className="space-y-6 pt-10" aria-busy="true">
            <p className="text-ink-2">Opening the list…</p>
            <SkeletonTable rows={8} columns={5} aria-hidden="true" />
          </div>
        ) : results.isError && !first ? (
          <Unavailable error={results.error} onRetry={() => results.refetch()} />
        ) : first ? (
          <>
            <Eyebrow className="pt-10">Shared list · read only</Eyebrow>
            <h1 className={`mt-2 ${TITLE}`}>{first.title}</h1>
            <p className="mt-2 text-ink-2">
              A read-only list shared from Prospektor. {businesses(rows.length)} shown{results.hasNextPage ? ' so far' : ''}. This link ends on <span className="tabular font-mono text-[0.75rem]">{day(first.expires_at)}</span>.
            </p>
            {rows.length === 0 ? (
              <p className="mt-10 text-ink-2">There is nothing to show in this list.</p>
            ) : (
              <div className="mt-8">
                <Table density="comfortable" aria-label={first.title} className={TABLE_CARD}>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Business</TableHead>
                      <TableHead className="max-md:hidden">Address</TableHead>
                      <TableHead className="max-md:hidden">Website</TableHead>
                      <TableHead className="max-md:hidden">Phone</TableHead>
                      <TableHead className="max-md:hidden">Email</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {rows.map((business, index) => (
                      <Row key={`${index}:${business.name}`} business={business} />
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            {results.hasNextPage ? (
              <div className="mt-6">
                <Button variant="outline" loading={results.isFetchingNextPage} onClick={() => results.fetchNextPage()}>
                  Show more
                </Button>
              </div>
            ) : null}
            {results.isFetchNextPageError ? (
              <p role="alert" className="mt-3 text-danger">
                The next businesses could not be loaded. Try again.
              </p>
            ) : null}
            <p className="type-hint mt-12 max-w-[44rem] text-ink-2">
              These details were published by each business or come from open place data, and may be out of date.{' '}
              <Link href="/attributions" className={link}>
                Data attribution
              </Link>
            </p>
          </>
        ) : null}
      </main>
    </div>
  )
}
