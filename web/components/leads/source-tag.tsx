import { Warning, CheckCircle, XCircle } from '@phosphor-icons/react/dist/ssr'
import { sourceName, sourceTag, verificationWords } from '@/lib/format'
import type { Contact } from '@/lib/types/api'
import { CodeChip } from '@/components/settings/look'
import { Swatch, type Legend } from '@/components/shell/legend'
import { cn } from '@/lib/utils'

/* A source's kind, as the map legend: open data is park, the business's own site is water,
   and a source that runs on the customer's key is contour. An unknown source has no swatch. */
const SOURCE_LEGEND: Record<string, Legend> = {
  overture: 'park',
  foursquare_os: 'park',
  alltheplaces: 'park',
  brreg: 'park',
  sirene: 'park',
  companies_house: 'park',
  site_crawl: 'water',
  google_places: 'contour',
  foursquare_api: 'contour',
  icypeas: 'contour',
  hunter: 'contour',
  pattern_guess: 'contour',
  serper: 'contour',
  brave_search: 'contour',
  apollo: 'contour',
  prospeo: 'contour',
}

export function SourceSwatch({ source, className }: { source: string; className?: string }) {
  const legend = SOURCE_LEGEND[source]
  return legend ? <Swatch legend={legend} className={cn('size-1.5', className)} /> : null
}

/**
 * Where a value came from, as a mono code chip beside it. Not a tooltip: provenance is always in view.
 * The dot is the flag for a found value, and turns verified when the email passed its check.
 */
export function SourceTag({ source, verified = false, long = false, className }: { source: string; verified?: boolean; long?: boolean; className?: string }) {
  return (
    <CodeChip dot={verified ? 'verified' : 'found'} title={sourceName(source)} className={cn('shrink-0 whitespace-nowrap', className)}>
      {long ? (
        `found by ${sourceName(source)}`
      ) : (
        <>
          <span className="sr-only">from </span>
          {sourceTag(source)}
        </>
      )}
      {verified ? <span className="sr-only">, verified</span> : null}
    </CodeChip>
  )
}

const VERIFIERS: Record<string, string> = { millionverifier: 'MillionVerifier' }

/** The service that checked an email, as its maker writes it. */
export const verifierName = (verifier: string) => VERIFIERS[verifier] ?? verifier.replace(/[_-]+/g, ' ')

/** Which service checked an email, as a chip with the verified dot: "verified by MillionVerifier". */
export function VerifiedBy({ verifier, className }: { verifier: string; className?: string }) {
  return (
    <CodeChip dot="verified" className={cn('shrink-0 whitespace-nowrap', className)}>
      verified by {verifierName(verifier)}
    </CodeChip>
  )
}

/** An email's check result: an icon and words, never colour alone. */
export function VerificationMark({ contact, withWords = false }: { contact: Pick<Contact, 'verification'>; withWords?: boolean }) {
  const { verification } = contact
  if (!verification && !withWords) return null
  const words = verificationWords(verification)
  const Icon = verification === 'ok' ? CheckCircle : verification === 'catch_all' || verification === 'unknown' ? Warning : verification ? XCircle : null
  const tone = verification === 'ok' ? 'text-verified' : verification === 'catch_all' || verification === 'unknown' ? 'text-caution' : verification ? 'text-danger' : 'text-ink-3'
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-1', tone)} title={withWords ? undefined : words}>
      {Icon ? <Icon aria-hidden="true" className="size-3.5" /> : null}
      <span className={withWords ? undefined : 'sr-only'}>{words}</span>
    </span>
  )
}
