/** Where sign-in lands when no destination was asked for. */
export const DEFAULT_NEXT = '/app'

const BASE = 'http://prospektor.invalid'

/**
 * The post-sign-in destination, only if it is a relative path on our own origin
 * (docs/10-security-compliance/security.md §6, open redirects). Anything else
 * falls back to the app's home.
 */
export function safeNext(value: string | null | undefined, fallback = DEFAULT_NEXT): string {
  if (!value || value.length > 2048) return fallback
  // One leading slash only: "//host" and "/\host" are read as another origin by browsers.
  if (!value.startsWith('/') || value.startsWith('//') || value.includes('\\')) return fallback
  // Tabs and newlines are stripped by URL parsers, which can turn "/\t/host" into "//host".
  if (/[\u0000-\u001f\u007f]/.test(value)) return fallback
  let url: URL
  try {
    url = new URL(value, BASE)
  } catch {
    return fallback
  }
  if (url.origin !== BASE) return fallback
  // The backend lives under /api; a redirect there would show raw JSON.
  if (url.pathname === '/api' || url.pathname.startsWith('/api/')) return fallback
  return `${url.pathname}${url.search}${url.hash}`
}

/** The sign-in address that returns to `path` afterwards. */
export function loginHref(path: string | null | undefined): string {
  const next = safeNext(path, '')
  return next && next !== DEFAULT_NEXT ? `/login?next=${encodeURIComponent(next)}` : '/login'
}
