/* The shapes the integrations screens use (docs/07-api/api-v2.md §13), from the generated contract
   (lib/types/openapi.d.ts). Nothing here is hand-written except the narrowed unions. */

import type { ExportSelection } from './api'
import type { components } from './openapi'

type Schemas = components['schemas']
type Narrow<T, N> = Omit<T, keyof N> & N

export type Provider = Schemas['Provider']

export type ContactPolicy = NonNullable<Schemas['ConnectionSettings']['contact_policy']>
export type ConnectionStatus = Schemas['Connection']['status']
/** `settings` is a free map in the contract; `contact_policy` is the one key the API accepts today. */
export type Connection = Narrow<Schemas['Connection'], { settings: { contact_policy?: ContactPolicy } & Record<string, unknown> }>
export type ConnectionPatch = { label?: string; settings?: { contact_policy?: ContactPolicy; plan?: Schemas['ConnectionSettings']['plan'] }; secret?: Record<string, string> }
/** A pasted key or webhook URL (`POST /connections`). `secret` takes the names in the provider's `secret_fields`. */
export type ConnectionCreate = Pick<Schemas['ConnectionCreate'], 'provider' | 'label' | 'secret'> & { send_test?: boolean }
export type ConnectionTest = Schemas['ConnectionTest']

export type Mapping = Schemas['Mapping']
export type ObjectKind = Mapping['object_kind']
export type WritePolicy = Mapping['write_policy']
export type SourceField = Schemas['SourceField']
export type Mappings = Schemas['Mappings']
export type MappingsWithSources = Schemas['MappingsWithSources']

export type PushPreview = Schemas['PushPreview']
export type PreviewRecord = Schemas['PreviewRecord']
export type SkippedCount = Schemas['SkippedCount']
export interface PushCreate {
  selection: ExportSelection
  options?: { contact_policy?: ContactPolicy }
}

export type SyncRun = Schemas['SyncRun']
export type RunStatus = SyncRun['status']
export type SyncItem = Schemas['SyncItem']
export type ItemStatus = SyncItem['status']
