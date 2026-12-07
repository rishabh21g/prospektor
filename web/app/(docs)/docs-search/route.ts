import { createFromSource } from 'fumadocs-core/search/server'
import { source } from '@/lib/docs/source'

/* The docs search box's index. Not under /api, which belongs to the backend, nor under /docs,
   where it could collide with a page's address. */
export const { GET } = createFromSource(source, { language: 'english' })
