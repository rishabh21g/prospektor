import { describe, expect, it, vi } from 'vitest'
import { canonicalJson, keyedSender, keyFor, singleFlight } from '../lib/idempotency'

describe('idempotency keys', () => {
  it('keeps the key while the body is the same, whatever the key order', () => {
    let n = 0
    const make = () => `key-${(n += 1)}`
    const first = keyFor(null, { region: 'Sydney', categories: ['dentist'] }, make)
    const again = keyFor(first, { categories: ['dentist'], region: 'Sydney' }, make)
    expect(again.key).toBe('key-1')
    const changed = keyFor(again, { categories: ['dentist'], region: 'Leeds' }, make)
    expect(changed.key).toBe('key-2')
  })

  it('writes equal bodies the same way', () => {
    expect(canonicalJson({ b: 1, a: [{ d: null, c: undefined }] })).toBe('{"a":[{"d":null}],"b":1}')
  })
})

describe('keyedSender', () => {
  it('keeps the key across a lost connection and takes a new one after a refusal, which the API would replay', async () => {
    let n = 0
    const keys: string[] = []
    const outcomes: (Error | string)[] = [new Error('network'), new Error('refused'), 'ok']
    const send = keyedSender(async (...[, key]: [object, string]) => {
      keys.push(key)
      const next = outcomes.shift()!
      if (next instanceof Error) throw next
      return next
    }, (error) => (error as Error).message === 'refused', () => `key-${(n += 1)}`)
    const body = { region: 'Sydney' }
    await expect(send(body)).rejects.toThrow('network')
    await expect(send(body)).rejects.toThrow('refused')
    await expect(send(body)).resolves.toBe('ok')
    expect(keys).toEqual(['key-1', 'key-1', 'key-2'])
  })
})

describe('singleFlight', () => {
  it('a double submit makes one request and both callers get its answer', async () => {
    let release: (value: string) => void = () => {}
    const request = vi.fn(() => new Promise<string>((resolve) => (release = resolve)))
    const submit = singleFlight(request)
    const first = submit()
    const second = submit()
    expect(request).toHaveBeenCalledTimes(1)
    release('srch_1')
    await expect(first).resolves.toBe('srch_1')
    await expect(second).resolves.toBe('srch_1')
    // Once it has settled, the next submit is a new request.
    void submit()
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('lets a retry through after a failure', async () => {
    const request = vi.fn().mockRejectedValueOnce(new Error('down')).mockResolvedValueOnce('ok')
    const submit = singleFlight(request)
    await expect(submit()).rejects.toThrow('down')
    await expect(submit()).resolves.toBe('ok')
  })
})
