/* Cursor pages into one list (api-v2.md §3). The table asks for the next page as the person
   scrolls; rows already seen are never repeated, even when the set changes between pages. */

import type { Page } from '@/lib/types/api'

export interface Merged<T> {
  rows: T[]
  nextCursor: string | null
  /** False while the search that owns the rows is still running. */
  complete: boolean
}

export function mergePages<T extends { id: string }>(pages: readonly (Page<T> & { complete?: boolean | null })[]): Merged<T> {
  const seen = new Set<string>()
  const rows: T[] = []
  for (const page of pages) {
    for (const row of page.data) {
      if (seen.has(row.id)) continue
      seen.add(row.id)
      rows.push(row)
    }
  }
  const last = pages[pages.length - 1]
  return { rows, nextCursor: last?.next_cursor ?? null, complete: pages.every((page) => page.complete !== false) }
}

/** Drops rows from cached pages without refetching (an optimistic "leave out"). */
export function withoutRows<P extends Page<{ id: string }>>(pages: readonly P[], gone: (id: string) => boolean): P[] {
  return pages.map((page) => ({ ...page, data: page.data.filter((row) => !gone(row.id)) }))
}
