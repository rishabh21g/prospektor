/* Run-time configuration, read on the server only (docs/12-lld/web.md §6).
   No NEXT_PUBLIC_ variable exists: the browser only ever calls its own origin. */

const env = (name: string) => (process.env[name] ?? '').trim()

const on = (name: string) => ['1', 'true', 'yes'].includes(env(name).toLowerCase())

/** The v2 screens are what is served. `PROSPEKTOR_WEB_V2=0` brings the v1 ones back until they are deleted (web.md §10). */
export const v2Enabled = () => !['0', 'false', 'no'].includes(env('PROSPEKTOR_WEB_V2').toLowerCase())

/** Answer /api/v2 from the in-repo fixtures instead of a backend, to walk the screens alone. */
export const mockEnabled = () => on('PROSPEKTOR_API_MOCK')

const ownOrigin = () => `http://127.0.0.1:${env('PORT') || '3220'}`

/** Where /api/* is forwarded and where server components fetch. */
export function apiInternalUrl(): string {
  if (mockEnabled()) return `${ownOrigin()}/mock`
  const configured = env('PROSPEKTOR_API_INTERNAL_URL').replace(/\/+$/, '')
  if (configured) return configured
  return process.env.NODE_ENV === 'production' ? 'http://api:8220' : 'http://127.0.0.1:8221'
}

/** `__Host-pk_session` needs HTTPS; plain-HTTP development uses `pk_session`, the name the API
    takes with PROSPEKTOR_COOKIE_SECURE=false (auth.md §4). Both sides read the same variable. */
export function sessionCookieName(): string {
  const local = mockEnabled() || process.env.NODE_ENV !== 'production'
  return env('PROSPEKTOR_SESSION_COOKIE_NAME') || (local ? 'pk_session' : '__Host-pk_session')
}

export const supportEmail = () => env('PROSPEKTOR_SUPPORT_EMAIL') || null

/** A tile source to use instead of the one in the map style files; null keeps OpenFreeMap. */
export const mapTilesUrl = () => env('PROSPEKTOR_MAP_TILES_URL') || null
