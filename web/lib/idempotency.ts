/* One Idempotency-Key per distinct request body (api-v2.md §3): a double click or a retry of
   the same search replays the first answer; a changed form gets a new key. */

export interface KeyedBody {
  body: string
  key: string
}

/** Key order must not make two equal bodies look different. */
export function canonicalJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).filter(([, item]) => item !== undefined)
    entries.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonicalJson(item)}`).join(',')}}`
  }
  return JSON.stringify(value) ?? 'null'
}

export function keyFor(previous: KeyedBody | null, body: unknown, newKey: () => string = () => crypto.randomUUID()): KeyedBody {
  const text = canonicalJson(body)
  return previous && previous.body === text ? previous : { body: text, key: newKey() }
}

/**
 * Sends with one key for as long as the body is the same, so a double click or a retry after a
 * lost connection replays the first answer. The API stores every answer below 500 under the key,
 * refusals included: after one (`refused`), the next attempt needs a new key or it gets the
 * same refusal back for a day.
 */
export function keyedSender<B, T>(run: (body: B, key: string) => Promise<T>, refused: (error: unknown) => boolean, newKey?: () => string): (body: B) => Promise<T> {
  let keyed: KeyedBody | null = null
  return async (body) => {
    keyed = keyFor(keyed, body, newKey)
    try {
      return await run(body, keyed.key)
    } catch (error) {
      if (refused(error)) keyed = null
      throw error
    }
  }
}

/** Runs one call at a time: while one is in flight, further calls get the same promise. */
export function singleFlight<A extends unknown[], T>(run: (...args: A) => Promise<T>): (...args: A) => Promise<T> {
  let inFlight: Promise<T> | null = null
  return (...args) => {
    if (inFlight) return inFlight
    inFlight = run(...args).finally(() => {
      inFlight = null
    })
    return inFlight
  }
}
