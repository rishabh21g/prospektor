/* The docs site's content: the repository's own docs/ folder, served at /docs (Fumadocs).
   Only the published sections are included; the older numbered design chapters are not.
   `dir` and `files` must be string literals: the bundler reads them (fumadocs-mdx/macro). */

import { loader } from 'fumadocs-core/source'
import { pageSchema } from 'fumadocs-core/source/schema'
import { defineDocs } from 'fumadocs-mdx/macro'
import { API_REFERENCE_DIR, openapi } from './openapi'

export const DOCS_BASE_URL = '/docs'

/* A page without front matter still builds; its title falls back to the file name. */
const docPageSchema = pageSchema.extend({ title: pageSchema.shape.title.optional() })

export const docs = defineDocs({
  dir: '../docs',
  docs: {
    schema: docPageSchema,
    files: [
      'index.md',
      'getting-started/**/*.md',
      'architecture/**/*.md',
      'self-hosting/**/*.md',
      'providers/**/*.md',
      'ai/**/*.md',
      'integrations/**/*.md',
      'api/**/*.md',
      'contributing/**/*.md',
      'reference/**/*.md',
    ],
  },
  meta: {
    files: [
      'meta.json',
      'getting-started/**/meta.json',
      'architecture/**/meta.json',
      'self-hosting/**/meta.json',
      'providers/**/meta.json',
      'ai/**/meta.json',
      'integrations/**/meta.json',
      'api/**/meta.json',
      'contributing/**/meta.json',
      'reference/**/meta.json',
    ],
  },
})

/* The Markdown pages, plus one generated reference page per API tag. */
export const source = loader({
  baseUrl: DOCS_BASE_URL,
  source: {
    docs: docs.toFumadocsSource(),
    openapi: await openapi.staticSource({ per: 'tag', baseDir: API_REFERENCE_DIR }),
  },
  plugins: [openapi.loaderPlugin()],
})
