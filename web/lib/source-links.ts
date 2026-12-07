/* A source that runs on the organisation's connection under Integrations (Apollo) takes no key of
   its own: it is linked to that connection instead. Pure. */

import { STATE_WORDS, stateOf } from '@/lib/sources'
import type { Connection } from '@/lib/types/integrations'
import type { Source } from '@/lib/types/sources'

export const INTEGRATIONS_HREF = '/app/integrations'

/** The API lists no key field for an organisation source that shares a connection. */
export const usesConnection = (source: Source) => source.credential_scope === 'org' && source.credential_fields.length === 0

/** The active connections this source may be linked to: the provider is named as the source is. */
export const linkableConnections = (source: Source, connections: Connection[] | undefined) =>
  (connections ?? []).filter((connection) => connection.provider === source.name && connection.status === 'active')

/** The connection the source is linked to, when it is still listed. */
export const linkedConnection = (source: Source, connections: Connection[] | undefined) =>
  source.connection ? (connections ?? []).find((connection) => connection.id === source.connection?.id) : undefined

/** The row's state in words: a linked source has no key to lack. */
export function linkStateWords(source: Source): string {
  const state = stateOf(source)
  return state === 'no_key' && usesConnection(source) ? 'Not linked yet' : STATE_WORDS[state]
}
