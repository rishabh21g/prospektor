'use client'

import { useState } from 'react'
import dynamic from 'next/dynamic'
import { useTheme } from 'next-themes'
import { useHydrated } from '@/lib/client/storage'
import { cn } from '@/lib/utils'
import type { MapCanvasProps } from './map-canvas'

/** Fills the frame, which already has the map's size, so nothing moves when the map arrives. */
function MapLoading() {
  return (
    <p role="status" className="appear-late flex size-full items-center justify-center text-ink-3">
      Loading the map…
    </p>
  )
}

// Loaded after first paint, and only on pages with a map; never on the server.
const MapCanvas = dynamic(() => import('./map-canvas'), { ssr: false, loading: MapLoading })

type Props = Omit<MapCanvasProps, 'theme' | 'onFail'> & {
  /** What the map shows, in words: the fallback when tiles or WebGL are unavailable. */
  summary: string
  className?: string
}

/** The map in its frame. If it cannot be drawn the search is not blocked: the area is stated in words. */
export function SearchMap({ summary, className, ...canvas }: Props) {
  const [failed, setFailed] = useState(false)
  const { resolvedTheme } = useTheme()
  const hydrated = useHydrated()

  return (
    <div className={cn('relative overflow-hidden bg-paper-sunk', className)} data-testid="map">
      {failed ? (
        <div className="flex size-full flex-col justify-center gap-1 p-6">
          <p className="type-strong text-ink">The map could not be loaded.</p>
          <p className="text-ink-2">{summary}</p>
        </div>
      ) : hydrated ? (
        <MapCanvas {...canvas} theme={resolvedTheme === 'dark' ? 'dark' : 'light'} onFail={() => setFailed(true)} />
      ) : null}
    </div>
  )
}
