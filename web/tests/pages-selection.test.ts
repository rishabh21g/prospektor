import { describe, expect, it, vi } from 'vitest'
import { mergePages, withoutRows } from '../lib/pages'
import { createSelectionStore, EVERYTHING, isSelected, NOTHING, selectedCount, setManySelected, setRange, setSelected, toApiSelection, toggle, toggleLoaded } from '../lib/selection'

const row = (id: string) => ({ id })

describe('cursor pages', () => {
  it('joins pages in order and reports the last cursor', () => {
    const merged = mergePages([
      { data: [row('a'), row('b')], next_cursor: 'c1' },
      { data: [row('c')], next_cursor: null },
    ])
    expect(merged.rows.map((r) => r.id)).toEqual(['a', 'b', 'c'])
    expect(merged.nextCursor).toBe(null)
    expect(merged.complete).toBe(true)
  })

  it('never repeats a row that moved between pages while the set was changing', () => {
    const merged = mergePages([
      { data: [row('a'), row('b')], next_cursor: 'c1', complete: false },
      { data: [row('b'), row('c')], next_cursor: 'c2', complete: false },
    ])
    expect(merged.rows.map((r) => r.id)).toEqual(['a', 'b', 'c'])
    expect(merged.complete).toBe(false)
    expect(merged.nextCursor).toBe('c2')
  })

  it('handles no pages', () => {
    expect(mergePages([])).toEqual({ rows: [], nextCursor: null, complete: true })
  })

  it('drops rows optimistically without touching cursors', () => {
    const pages = withoutRows([{ data: [row('a'), row('b')], next_cursor: 'c1' }], (id) => id === 'a')
    expect(pages).toEqual([{ data: [row('b')], next_cursor: 'c1' }])
  })
})

describe('selection', () => {
  it('survives page fetches: it is ids, not positions on a page', () => {
    let selection = toggle(NOTHING, 'a')
    // A new page arriving changes nothing about what is selected.
    const loadedAfterFetch = ['a', 'b', 'c', 'd']
    expect(loadedAfterFetch.filter((id) => isSelected(selection, id))).toEqual(['a'])
    selection = toggle(selection, 'd')
    expect(selectedCount(selection, null)).toBe(2)
  })

  it('selects a range with shift', () => {
    const selection = setRange(NOTHING, ['a', 'b', 'c', 'd'], 'd', 'b', true)
    expect(['a', 'b', 'c', 'd'].map((id) => isSelected(selection, id))).toEqual([false, true, true, true])
  })

  it('the header box ticks every loaded row, then clears', () => {
    const all = toggleLoaded(toggle(NOTHING, 'a'), ['a', 'b'])
    expect(selectedCount(all, null)).toBe(2)
    expect(toggleLoaded(all, ['a', 'b'])).toBe(NOTHING)
  })

  it('"everything matching" is sent as the filter with the unticked rows, never as ids', () => {
    const selection = setSelected(EVERYTHING, 'x', false)
    expect(isSelected(selection, 'not-loaded-yet')).toBe(true)
    expect(isSelected(selection, 'x')).toBe(false)
    expect(selectedCount(selection, 1469)).toBe(1468)
    expect(selectedCount(selection, null)).toBe(null)
    expect(toApiSelection(selection, { search_id: 's', has_email: true })).toEqual({ filter: { search_id: 's', has_email: true }, exclude_ids: ['x'] })
    expect(toApiSelection(EVERYTHING, { search_id: 's' })).toEqual({ filter: { search_id: 's' } })
    expect(toApiSelection(toggle(NOTHING, 'a'), {})).toEqual({ ids: ['a'] })
  })

  it('returns the same object when nothing changed, so rows do not re-render', () => {
    const selection = toggle(NOTHING, 'a')
    expect(setSelected(selection, 'a', true)).toBe(selection)
  })

  it('the store tells listeners only on a real change', () => {
    const store = createSelectionStore()
    const listener = vi.fn()
    store.subscribe(listener)
    store.set((current) => toggle(current, 'a'))
    store.set((current) => setSelected(current, 'a', true))
    expect(listener).toHaveBeenCalledTimes(1)
  })

  it('ticks and unticks many rows with one copy of the set, in either mode', () => {
    const ids = Array.from({ length: 5000 }, (_, index) => `lead_${index}`)
    const all = setManySelected(NOTHING, ids, true)
    expect(selectedCount(all, null)).toBe(5000)
    // Nothing to change: the same object, so no subscriber is woken.
    expect(setManySelected(all, ids.slice(0, 10), true)).toBe(all)
    expect(selectedCount(setManySelected(all, ids.slice(0, 10), false), null)).toBe(4990)
    const everythingBut = setManySelected(EVERYTHING, ['a', 'b'], false)
    expect([isSelected(everythingBut, 'a'), isSelected(everythingBut, 'c'), selectedCount(everythingBut, 10)]).toEqual([false, true, 8])
    expect(setManySelected(everythingBut, ['a', 'b'], true)).toEqual(EVERYTHING)
  })
})
