import { describe, expect, it } from 'vitest'
import { leadsQuery, nextSort, viewFromQuery, viewKey, viewToQuery } from '../lib/filters'

describe('the leads view in the URL', () => {
  it('round-trips filters and sort', () => {
    const view = viewFromQuery(new URLSearchParams('has_email=true&q=dental&min_score=70&sort=-created_at&verification=ok,catch_all'))
    expect(view).toEqual({ filter: { has_email: true, q: 'dental', min_score: 70, verification: 'ok,catch_all' }, sort: '-created_at' })
    expect(viewFromQuery(viewToQuery(view))).toEqual(view)
  })

  it('ignores what it does not know and what is malformed', () => {
    const view = viewFromQuery(new URLSearchParams('has_email=yes&sort=password&min_score=abc&utm=x&q=%20'))
    expect(view).toEqual({ filter: {}, sort: null })
  })

  it('keeps parameters that are not part of the view', () => {
    const next = viewToQuery({ filter: { has_phone: true }, sort: null }, new URLSearchParams('lead=lead_1&has_email=true&sort=name'))
    expect(next.toString()).toBe('lead=lead_1&has_phone=true')
  })

  it('gives the same key whatever order the filter was built in', () => {
    const a = viewKey({ filter: { q: 'x', has_email: true }, sort: 'name' })
    const b = viewKey({ filter: { has_email: true, q: 'x' }, sort: 'name' })
    expect(a).toBe(b)
    expect(viewKey({ filter: { has_email: true }, sort: 'name' })).not.toBe(a)
  })

  it('builds the API query with cursor, limit and the separate count', () => {
    expect(leadsQuery({ filter: { has_email: true }, sort: '-score', cursor: 'abc', limit: 200 })).toBe('?has_email=true&sort=-score&limit=200&cursor=abc')
    expect(leadsQuery({ filter: {}, sort: null, limit: 1, includeTotal: true })).toBe('?limit=1&include_total=true')
    expect(leadsQuery({ filter: {}, sort: null })).toBe('')
  })

  it('cycles a column through sorted, reversed and the default', () => {
    expect(nextSort(null, 'name')).toBe('name')
    expect(nextSort('name', 'name')).toBe('-name')
    expect(nextSort('-name', 'name')).toBe(null)
    expect(nextSort('name', 'created_at')).toBe('-created_at')
  })
})
