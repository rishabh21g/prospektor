import { cn } from '@/lib/utils'

/** The map legend: water is places, park is open and verified, road is work in progress, contour is the customer's own. */
export type Legend = 'water' | 'park' | 'road' | 'contour'

const MARK: Record<Legend, string> = {
  water: 'bg-map-water',
  park: 'bg-map-park',
  road: 'bg-map-road',
  contour: 'bg-map-contour',
}

/** A small legend dot beside a label. Decoration only: the label carries the meaning. */
export function Swatch({ legend, className }: { legend: Legend; className?: string }) {
  return <span aria-hidden="true" className={cn('inline-block size-1.5 shrink-0 rounded-full', MARK[legend], className)} />
}

export type DotTone = 'flag' | 'verified' | 'caution' | 'danger' | 'muted'

const TONE: Record<DotTone, string> = {
  flag: 'bg-flag',
  verified: 'bg-verified',
  caution: 'bg-caution',
  danger: 'bg-danger',
  muted: 'bg-ink-3',
}

/** The accent dot: the active destination, a running search. Decoration only. */
export function Dot({ tone = 'flag', className }: { tone?: DotTone; className?: string }) {
  return <span aria-hidden="true" className={cn('inline-block size-1.5 shrink-0 rounded-full', TONE[tone], className)} />
}

interface MapBackdropProps {
  texture?: 'contours' | 'grid'
  tint?: Legend
  /** Where it sits and how it fades (a mask). The parent is `relative isolate`. */
  className?: string
}

/** A map-sheet texture behind a region's content. */
export function MapBackdrop({ texture = 'contours', tint, className }: MapBackdropProps) {
  return (
    <div aria-hidden="true" className={cn('pointer-events-none absolute inset-0 -z-10 overflow-hidden', className)}>
      <div
        className={cn('size-full', texture === 'grid' ? 'map-grid' : 'map-contours')}
        style={tint ? ({ '--map-tint': `var(--map-${tint})` } as React.CSSProperties) : undefined}
      />
    </div>
  )
}
