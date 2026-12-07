/* Every provider and tool mark the site shows, in one place. Brand paths come unmodified from
   Simple Icons (CC0); a provider Simple Icons lacks shows the icon from its own website, kept in
   public/brands. The marks belong to their owners and sit beside the written name only. */

import type { ComponentType } from 'react'
import type { IconProps } from '@phosphor-icons/react'
import { BracketsCurly, Buildings, FileCsv, Globe, Storefront, WebhooksLogo } from '@phosphor-icons/react/dist/ssr'
import {
  siAnthropic,
  siBrave,
  siDocker,
  siFoursquare,
  siGithub,
  siGooglemaps,
  siHubspot,
  siModelcontextprotocol,
  siOllama,
  siOpenrouter,
  siOpenstreetmap,
  type SimpleIcon,
} from 'simple-icons'
import { cn } from '@/lib/utils'

type Mark = { brand: SimpleIcon } | { glyph: ComponentType<IconProps> } | { image: string }

const MARKS = {
  website: { glyph: Globe },
  csv: { glyph: FileCsv },
  json: { glyph: BracketsCurly },
  webhooks: { glyph: WebhooksLogo },
  hubspot: { brand: siHubspot },
  googleplaces: { brand: siGooglemaps },
  foursquare: { brand: siFoursquare },
  openstreetmap: { brand: siOpenstreetmap },
  brave: { brand: siBrave },
  anthropic: { brand: siAnthropic },
  openrouter: { brand: siOpenrouter },
  ollama: { brand: siOllama },
  docker: { brand: siDocker },
  github: { brand: siGithub },
  mcp: { brand: siModelcontextprotocol },
  overture: { image: '/brands/overture.png' },
  alltheplaces: { glyph: Storefront },
  registers: { glyph: Buildings },
  serper: { image: '/brands/serper.png' },
  openai: { image: '/brands/openai.svg' },
  icypeas: { image: '/brands/icypeas.png' },
  hunter: { image: '/brands/hunter.png' },
  prospeo: { image: '/brands/prospeo.png' },
  findymail: { image: '/brands/findymail.png' },
  anymailfinder: { image: '/brands/anymailfinder.png' },
  millionverifier: { image: '/brands/millionverifier.png' },
  zerobounce: { image: '/brands/zerobounce.png' },
  neverbounce: { image: '/brands/neverbounce.png' },
  apollo: { image: '/brands/apollo.svg' },
  clay: { image: '/brands/clay.png' },
} satisfies Record<string, Mark>

export type ProviderId = keyof typeof MARKS

/** A provider's mark, drawn in the text colour. Decorative: the name is always written beside it. */
export function ProviderIcon({ id, className }: { id: ProviderId; className?: string }) {
  const mark: Mark = MARKS[id]
  if ('image' in mark) {
    // eslint-disable-next-line @next/next/no-img-element -- a 16px decorative mark; next/image adds nothing here
    return <img src={mark.image} alt="" aria-hidden="true" width={16} height={16} className={cn('size-4 shrink-0 rounded-[4px] object-contain', className)} />
  }
  if ('glyph' in mark) return <mark.glyph aria-hidden="true" className={cn('size-4 shrink-0', className)} />
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={cn('size-4 shrink-0', className)}>
      <path d={mark.brand.path} />
    </svg>
  )
}
