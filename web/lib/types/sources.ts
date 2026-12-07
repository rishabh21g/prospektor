/* The shapes the Data sources screen uses (docs/07-api/api-v2.md §12), from the generated contract. */

import type { components } from './openapi'

type Schemas = components['schemas']

export type Source = Schemas['Source']
export type SourcePurgeState = Schemas['SourcePurgeState']
export type SourceTest = Schemas['SourceTest']

/** The caps of a source that runs on the organisation's own key. `null` removes one. */
export interface SourceCaps {
  max_calls_per_search?: number | null
  max_calls_per_month?: number | null
  max_usd_per_search?: number | null
}

export interface SourcePatch {
  enabled?: boolean
  settings?: SourceCaps
  /** Links a source that shares the organisation's connection (Apollo) to that connection. */
  connection_id?: string
}
