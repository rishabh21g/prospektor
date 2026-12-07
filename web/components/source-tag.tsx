'use client'

import { Badge } from '@/components/wensity/badge'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/wensity/tooltip'
import { cn } from '@/lib/utils'
import type { SourceKind } from '@/lib/sample'

export const SOURCE_MEANING: Record<SourceKind, string> = {
  overture: 'Listed in the open place data.',
  'overture+site': "Listed in the open place data, and the same value was found on the business's own website.",
  page: "Not in the place data. Found on this page of the business's own website.",
}

/* Dataset values stay quiet; anything the crawl touched carries colour. */
const TONE: Record<SourceKind, string> = {
  overture: 'border-line text-text-1',
  'overture+site': 'border-primary-text/45 bg-primary-text/10 text-primary-text',
  page: 'border-strike/70 bg-strike/20 text-text-0',
}

interface SourceTagProps {
  source: SourceKind
  /** For `page`, the path the value was found on. */
  page?: string
  className?: string
}

/* The CSV's source values stay as they are; the tag shows these words instead. */
const LABEL: Record<Exclude<SourceKind, 'page'>, string> = { overture: 'places data', 'overture+site': 'places data + site' }

/** One provenance tag. Focusable, so the meaning is reachable by keyboard. */
export function SourceTag({ source, page, className }: SourceTagProps) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="outline"
          size="sm"
          radius="sm"
          tabIndex={0}
          className={cn('readout h-5 cursor-help px-1.5 text-[10.5px]', TONE[source], className)}
        >
          {source === 'page' ? page : LABEL[source]}
        </Badge>
      </TooltipTrigger>
      <TooltipContent className="max-w-60">{SOURCE_MEANING[source]}</TooltipContent>
    </Tooltip>
  )
}
