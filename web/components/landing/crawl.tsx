import { CopyButton } from '@/components/osui/copy-button'
import { cn } from '@/lib/utils'
import { CRAWL, CRAWL_MOCK } from './content'
import { Feature } from './feature'
import { Legend, MockCard, PixelGrid, type Square } from './mock'

const SQUARE: Record<string, Square> = { d: 'dark', f: 'flame', e: 'empty' }
const SQUARES = Array.from(CRAWL_MOCK.grid, (letter) => SQUARE[letter]!)

/** One site read page by page, the values it gave up with their pages, and the search's total. */
function CrawlMock() {
  const email = CRAWL_MOCK.rows[0]!.value
  return (
    <MockCard label="Example website crawl, for an invented business" className="lp-card p-6 sm:p-8">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="font-mono text-sm text-ink">{CRAWL_MOCK.site}</p>
        <p className="text-[13px] text-ink-2">{CRAWL_MOCK.meta}</p>
      </div>
      <div className="mt-4 grid gap-6 sm:grid-cols-[minmax(0,1fr)_11rem]">
        <ul>
          {CRAWL_MOCK.rows.map((row) => {
            const blocked = row.mark === '−'
            return (
              <li key={row.path} className="flex items-center gap-3 border-b border-line py-3 text-sm">
                <span aria-hidden="true" className={cn('w-3 font-mono', blocked ? 'text-ink-3' : 'text-flag-text')}>
                  {row.mark}
                </span>
                <code className={cn('lp-code', blocked ? 'text-ink-3 line-through' : 'underline decoration-flag decoration-2 underline-offset-4')}>{row.path}</code>
                <span className={cn('min-w-0 flex-1 truncate', blocked ? 'text-ink-3' : 'text-ink')}>{row.value}</span>
                {row.note ? <span className="shrink-0 text-xs text-ink-2 max-sm:hidden">{row.note}</span> : null}
              </li>
            )
          })}
        </ul>
        <aside className="border-l border-dashed border-line-strong pl-4 text-[13px] leading-5 text-ink-2">
          <p className="flex items-center gap-2 text-sm text-ink">
            <span aria-hidden="true" className="size-1.5 bg-flag" />
            Why
          </p>
          <p className="mt-2">{CRAWL_MOCK.why}</p>
        </aside>
      </div>
      <div className="mt-6 border-t border-line pt-5">
        <p className="text-[13px] text-ink-2">{CRAWL_MOCK.resultLabel}</p>
        <div className="mt-2 flex flex-wrap items-end justify-between gap-4">
          <div className="min-w-0">
            <p className="text-[2.5rem] leading-none tracking-[-0.03em] text-ink">
              {CRAWL_MOCK.result.found.toLocaleString('en')} <span className="text-lg tracking-normal text-ink-2">of {CRAWL_MOCK.result.of.toLocaleString('en')} businesses</span>
            </p>
            <PixelGrid squares={SQUARES} className="mt-3 w-60" />
          </div>
          <CopyButton value={email} label="Copy email" aria-label={`Copy ${email}`} className="h-9 border-line-strong bg-transparent text-ink shadow-none active:shadow-none" />
        </div>
        <Legend
          items={[
            { square: 'dark', label: 'from place data' },
            { square: 'flame', label: 'found on the website' },
            { square: 'empty', label: 'none yet' },
          ]}
        />
      </div>
    </MockCard>
  )
}

export function Crawl() {
  return (
    <Feature copy={CRAWL} tone="sheet" flip>
      <CrawlMock />
    </Feature>
  )
}
