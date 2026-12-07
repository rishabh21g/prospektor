/* Which rows are ticked (screens.md §8.4). Either a set of ids, or "everything matching the
   filter" minus the rows unticked since. It never depends on which pages are loaded, so it
   survives every page fetch; changing the filter is what clears it. */

import type { LeadFilter, LeadSelection } from '@/lib/types/api'

export type Selection = { mode: 'ids'; ids: ReadonlySet<string> } | { mode: 'filter'; excluded: ReadonlySet<string> }

export const NOTHING: Selection = { mode: 'ids', ids: new Set() }
export const EVERYTHING: Selection = { mode: 'filter', excluded: new Set() }

export const isSelected = (selection: Selection, id: string) =>
  selection.mode === 'ids' ? selection.ids.has(id) : !selection.excluded.has(id)

function withMember(set: ReadonlySet<string>, id: string, present: boolean): ReadonlySet<string> {
  if (set.has(id) === present) return set
  const next = new Set(set)
  if (present) next.add(id)
  else next.delete(id)
  return next
}

export function setSelected(selection: Selection, id: string, selected: boolean): Selection {
  if (selection.mode === 'ids') {
    const ids = withMember(selection.ids, id, selected)
    return ids === selection.ids ? selection : { mode: 'ids', ids }
  }
  const excluded = withMember(selection.excluded, id, !selected)
  return excluded === selection.excluded ? selection : { mode: 'filter', excluded }
}

export const toggle = (selection: Selection, id: string) => setSelected(selection, id, !isSelected(selection, id))

/** Many rows at once, with one copy of the set however many there are. */
export function setManySelected(selection: Selection, ids: readonly string[], selected: boolean): Selection {
  const filter = selection.mode === 'filter'
  const before = filter ? selection.excluded : selection.ids
  // In "everything" mode the set holds the unticked rows, so ticking removes from it.
  const present = filter ? !selected : selected
  if (ids.every((id) => before.has(id) === present)) return selection
  const next = new Set(before)
  for (const id of ids) {
    if (present) next.add(id)
    else next.delete(id)
  }
  return filter ? { mode: 'filter', excluded: next } : { mode: 'ids', ids: next }
}

/** Shift-click: every row between the two, inclusive, takes the state the clicked row is given. */
export function setRange(selection: Selection, orderedIds: readonly string[], fromId: string, toId: string, selected: boolean): Selection {
  const from = orderedIds.indexOf(fromId)
  const to = orderedIds.indexOf(toId)
  if (from < 0 || to < 0) return setSelected(selection, toId, selected)
  return setManySelected(selection, orderedIds.slice(Math.min(from, to), Math.max(from, to) + 1), selected)
}

/** The header checkbox: tick every loaded row, or untick them all when they already are. */
export function toggleLoaded(selection: Selection, loadedIds: readonly string[]): Selection {
  const all = loadedIds.length > 0 && loadedIds.every((id) => isSelected(selection, id))
  return all ? NOTHING : setManySelected(selection, loadedIds, true)
}

/** How many are selected; null when it is "everything" and the total is not known yet. */
export function selectedCount(selection: Selection, total: number | null): number | null {
  if (selection.mode === 'ids') return selection.ids.size
  return total === null ? null : Math.max(0, total - selection.excluded.size)
}

export const isEmpty = (selection: Selection) => selection.mode === 'ids' && selection.ids.size === 0

/** What the API is sent: ids, or the filter with the rows the person unticked. */
export function toApiSelection(selection: Selection, filter: LeadFilter): LeadSelection {
  if (selection.mode === 'ids') return { ids: [...selection.ids] }
  return selection.excluded.size > 0 ? { filter, exclude_ids: [...selection.excluded] } : { filter }
}

export interface Store<T> {
  get(): T
  set(next: T | ((current: T) => T)): void
  subscribe(listener: () => void): () => void
}

export type SelectionStore = Store<Selection>
/** The row (or map pin) under the pointer, by lead id. */
export type HoverStore = Store<string | null>

/** A value its readers subscribe to one by one, so a change re-renders only those it concerns. */
export function createStore<T>(initial: T): Store<T> {
  let current = initial
  const listeners = new Set<() => void>()
  return {
    get: () => current,
    set(next) {
      const value = typeof next === 'function' ? (next as (current: T) => T)(current) : next
      if (value === current) return
      current = value
      listeners.forEach((listener) => listener())
    },
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
  }
}

/** A store rows subscribe to one by one, so ticking a row re-renders that row only. */
export const createSelectionStore = (initial: Selection = NOTHING): SelectionStore => createStore(initial)

export const createHoverStore = (): HoverStore => createStore<string | null>(null)
