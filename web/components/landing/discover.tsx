import { MapPin } from '@phosphor-icons/react/dist/ssr'
import { cn } from '@/lib/utils'
import { DISCOVER, DISCOVER_MOCK } from './content'
import { Feature } from './feature'
import { MeterCell, MockCard, MockTabs, StatPanel, StatusPill } from './mock'

/** A search's first screen: what was found, and from where. */
function SearchMock() {
  return (
    <MockCard label="Example search results, for invented businesses">
      <MockTabs tabs={['Results', 'Map']} meta={DISCOVER_MOCK.query} />
      <StatPanel stats={DISCOVER_MOCK.stats} className="mt-6" />
      <div className="mt-6 flex items-center justify-between gap-4 border-b border-line pb-3">
        <p className="text-[15px] text-ink">{DISCOVER_MOCK.listTitle}</p>
        <p className="truncate font-mono text-xs text-ink-2">{DISCOVER_MOCK.listMeta}</p>
      </div>
      <ul className="mt-1">
        {DISCOVER_MOCK.rows.map((row, index) => (
          <li key={row.name} className={cn('flex items-center gap-4 border-b border-line px-3 py-3.5 last:border-b-0', index === 1 && 'lp-row-active border-transparent')}>
            <MapPin aria-hidden="true" weight="duotone" className={cn('size-5 shrink-0', index === 1 ? 'text-flag' : 'text-ink-3')} />
            <div className="min-w-0 flex-1">
              <p className="truncate text-[15px] text-ink">{row.name}</p>
              <p className="mt-0.5 truncate text-[13px] text-ink-2">
                {row.sub} <span aria-hidden="true">·</span> <span className="font-mono text-flag-text">{row.source}</span>
              </p>
            </div>
            <MeterCell label={`${row.name}: place confidence`} share={row.confidence} />
            <StatusPill tone={row.contact === 'Email' ? 'found' : 'watch'}>{row.contact}</StatusPill>
          </li>
        ))}
      </ul>
    </MockCard>
  )
}

export function Discover() {
  return (
    <Feature copy={DISCOVER} tone="pine">
      <SearchMock />
    </Feature>
  )
}
