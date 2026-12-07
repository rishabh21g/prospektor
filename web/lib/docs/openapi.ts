/* The HTTP API reference in the docs site, built from the OpenAPI snapshot in docs/.
   The snapshot is imported, not read from disk, so the built site needs no docs/ folder at run time.
   When the snapshot moves, change this one import. */

import type { Document } from 'fumadocs-openapi'
import { createOpenAPI } from 'fumadocs-openapi/server'
import spec from '../../../docs/api/openapi.json'

/** Where the reference pages sit under /docs. */
export const API_REFERENCE_DIR = 'api/reference'

export const openapi = createOpenAPI({ input: { prospektor: spec as unknown as Document } })
