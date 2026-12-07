import { describe, expect, it } from 'vitest'
import { coversLittleOf, isLargeArea } from '@/lib/geo'

describe('coversLittleOf', () => {
  const california: [number, number, number, number] = [-124.48, 32.53, -114.13, 42.01]
  const sydneyCity: [number, number, number, number] = [151.19, -33.89, 151.23, -33.85]

  it('says a 20 km circle on the middle of a state covers little of it', () => {
    expect(coversLittleOf(california, [-119.42, 36.78], 20)).toBe(true)
  })

  it('says nothing for a city the circle already contains', () => {
    expect(coversLittleOf(sydneyCity, [151.21, -33.87], 10)).toBe(false)
  })

  it('stops once the radius is widened to reach the corners', () => {
    expect(coversLittleOf(sydneyCity, [151.21, -33.87], 0.5)).toBe(true)
    expect(coversLittleOf(sydneyCity, [151.21, -33.87], 1)).toBe(false)
  })
})

describe('isLargeArea', () => {
  it('is true of a state and false of a city or a metropolitan area', () => {
    expect(isLargeArea([-124.48, 32.53, -114.13, 42.01])).toBe(true)
    expect(isLargeArea([151.19, -33.89, 151.23, -33.85])).toBe(false)
    // Greater London.
    expect(isLargeArea([-0.51, 51.29, 0.33, 51.69])).toBe(false)
  })
})
