import { describe, expect, it } from 'vitest'
import { countLine, isRefreshing } from '../lib/pending'

describe('isRefreshing', () => {
  it('is true while the previous answer stands in', () => {
    expect(isRefreshing({ isPlaceholderData: true })).toBe(true)
    expect(isRefreshing({ isPlaceholderData: true, isRefetching: false, isFetchingNextPage: true }, { refetches: true })).toBe(true)
  })

  it('ignores a re-read unless asked to count it', () => {
    expect(isRefreshing({ isPlaceholderData: false, isRefetching: true })).toBe(false)
    expect(isRefreshing({ isPlaceholderData: false, isRefetching: true }, { refetches: true })).toBe(true)
  })

  it('never counts loading a further page', () => {
    expect(isRefreshing({ isPlaceholderData: false, isRefetching: true, isFetchingNextPage: true }, { refetches: true })).toBe(false)
  })

  it('is false when the rows are the answer', () => {
    expect(isRefreshing({ isPlaceholderData: false, isRefetching: false, isFetchingNextPage: false }, { refetches: true })).toBe(false)
  })
})

describe('countLine', () => {
  const words = (total: number) => `${total} businesses`

  it('says it is updating instead of a number from the previous filter', () => {
    expect(countLine({ updating: true, counting: false, total: 42 }, words)).toBe('Updating…')
  })

  it('gives the count once it is known', () => {
    expect(countLine({ updating: false, counting: false, total: 0 }, words)).toBe('0 businesses')
    expect(countLine({ updating: false, counting: true, total: 7 }, words)).toBe('7 businesses')
  })

  it('says it is counting while the count is on its way, and nothing when it is not', () => {
    expect(countLine({ updating: false, counting: true, total: null }, words)).toBe('Counting…')
    expect(countLine({ updating: false, counting: false, total: null }, words)).toBe('')
  })
})
