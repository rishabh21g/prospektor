/* The shapes the settings and usage screens use, from the generated contract
   (lib/types/openapi.d.ts). Nothing here is hand-written except the narrowed unions. */

import type { components } from './openapi'

type Schemas = components['schemas']

export type Member = Schemas['Member']
export type Invitation = Schemas['Invitation']
export type InvitationCreated = Schemas['InvitationCreated']
export type OrgPatch = Schemas['OrgPatch']
export type OrgDeleted = Schemas['OrgDeleted']

export type ApiKey = Schemas['ApiKey']
export type ApiKeyCreated = Schemas['ApiKeyCreated']
export type KeyScope = 'read' | 'write' | 'enrich'
export interface ApiKeyCreate {
  label: string
  scopes: KeyScope[]
  /** Asked for only when the session is older than 15 minutes (auth.md §4). */
  current_password?: string
}

export type SessionEntry = Schemas['SessionEntry']

export type LedgerEntry = Schemas['LedgerEntry']
export type LedgerKind = 'grant' | 'reserve' | 'release' | 'settle' | 'charge' | 'refund' | 'adjust'
export type UsageRow = Schemas['UsageRow']
export type Usage = Schemas['Usage']

export type SuppressionKind = 'email' | 'domain'
export type SuppressionOrigin = 'manual' | 'import' | 'lead_action' | 'integration' | 'operator'
export type SuppressionEntry = Schemas['SuppressionEntry']
export type SuppressionAdded = Schemas['Added']
export type SuppressionImported = Schemas['Imported']
export type SuppressionCheck = Schemas['CheckResult']
