export type PageSearchParams = Record<string, string | string[] | undefined>

/** A page's `searchParams` as a URLSearchParams, first value of each. */
export function toQuery(params: PageSearchParams): URLSearchParams {
  const out = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    const first = Array.isArray(value) ? value[0] : value
    if (first !== undefined) out.set(key, first)
  }
  return out
}
