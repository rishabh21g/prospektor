/* The shapes of the share-link endpoints (api-v2.md §22), from the generated contract
   (lib/types/openapi.d.ts). Nothing here is hand-written except the request with its defaults. */

import type { components } from './openapi'

type Schemas = components['schemas']

export type ShareLink = Schemas['ShareLink']
export type ShareLinkCreated = Schemas['ShareLinkCreated']
export type SharedBusiness = Schemas['SharedBusiness']
export type SharedResults = Schemas['SharedResults']

/** What a link points at: exactly one of the two. */
export type ShareTarget = { search_id: string } | { list_id: string }

export type ShareLinkCreate = ShareTarget & { title?: string; expires_in_days?: number }
