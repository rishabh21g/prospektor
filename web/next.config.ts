import path from 'node:path'
import type { NextConfig } from 'next'
import { createMDX } from 'fumadocs-mdx/next'

/* This file must import nothing from the project: the production image copies it alone
   beside .next (deploy/web.Dockerfile). The same rules are in lib/config.ts; keep them equal. */
const env = (name: string) => (process.env[name] ?? '').trim()
const mock = ['1', 'true', 'yes'].includes(env('PROSPEKTOR_API_MOCK').toLowerCase())
const backend =
  env('PROSPEKTOR_API_INTERNAL_URL').replace(/\/+$/, '') ||
  (process.env.NODE_ENV === 'production' ? 'http://api:8220' : 'http://127.0.0.1:8221')

/* The part of the policy that cannot break a page (docs/10-security-compliance/security.md §6, §7):
   no framing, no <base> or plugin tricks, no type sniffing, a short referrer. The script, style and
   connect rules need a nonce per request and a pass in a browser; they are not set here yet. */
const securityHeaders = [
  { key: 'Content-Security-Policy', value: "frame-ancestors 'none'; base-uri 'self'; object-src 'none'" },
  { key: 'X-Frame-Options', value: 'DENY' },
  { key: 'X-Content-Type-Options', value: 'nosniff' },
  { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
]

/* A share link's address is its secret (docs/adr/0017-share-links-for-results.md): the page is
   never indexed or cached, and a click on a business's website does not carry the address on. */
const sharedPageHeaders = [
  { key: 'X-Robots-Tag', value: 'noindex, nofollow, noarchive' },
  { key: 'Referrer-Policy', value: 'no-referrer' },
  { key: 'Cache-Control', value: 'private, no-store' },
]

const nextConfig: NextConfig = {
  reactStrictMode: true,
  poweredByHeader: false,
  // The repository root, so the docs site can read ../docs; pinned so no other lockfile is picked.
  turbopack: { root: path.join(__dirname, '..') },
  // Same origin for pages and API (ADR-0006). Local development has no Traefik, so this
  // forwards /api/* to the backend; in production Traefik's path rule answers first.
  // The destination is fixed when the server starts (`next dev`) or is built (`next build`).
  // Pages only: answers under /api keep the backend's own headers.
  async headers() {
    // The later rule wins where both set a header.
    return [
      { source: '/((?!api/).*)', headers: securityHeaders },
      { source: '/s/:token', headers: sharedPageHeaders },
    ]
  },
  async rewrites() {
    return [{ source: '/api/:path*', destination: mock ? '/mock/api/:path*' : `${backend}/api/:path*` }]
  },
}

/* Compiles the docs site's Markdown (lib/docs/source.ts) at build time; nothing is read at run time. */
const withMDX = createMDX()

export default withMDX(nextConfig)
