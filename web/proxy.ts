/* The edge check (docs/12-lld/web.md §5.2). Presence of the session cookie only: the real
   check is the app layout's call to GET /api/v2/auth/session.

   Until v2 replaces v1, both dashboards want /app. v1 keeps it by default; with
   PROSPEKTOR_WEB_V2=1 this file serves the v2 dashboard there from app/(v2)/v2/app.
   At the cut-over: delete app/(v1), move app/(v2)/v2/app to app/(v2)/app, drop the flag. */

import { NextResponse, type NextRequest } from 'next/server'
import { sessionCookieName, v2Enabled } from '@/lib/config'
import { loginHref } from '@/lib/safe-next'

const V2_PUBLIC = new Set(['/login', '/signup', '/reset-password', '/verify-email'])

const under = (pathname: string, root: string) => pathname === root || pathname.startsWith(`${root}/`)

const notFound = (request: NextRequest) => NextResponse.rewrite(new URL('/_v2-not-found', request.url), { status: 404 })

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl

  // The folder the v2 dashboard lives in is never an address of its own.
  if (under(pathname, '/v2')) return notFound(request)

  if (!v2Enabled()) return V2_PUBLIC.has(pathname) ? notFound(request) : NextResponse.next()

  if (under(pathname, '/app')) {
    if (!request.cookies.has(sessionCookieName())) {
      return NextResponse.redirect(new URL(loginHref(`${pathname}${search}`), request.url))
    }
    return NextResponse.rewrite(new URL(`/v2${pathname}${search}`, request.url))
  }

  // The landing page whose buttons lead to sign-up; without the flag `/` leads to the v1 app.
  if (pathname === '/') return NextResponse.rewrite(new URL(`/v2/home${search}`, request.url))

  return NextResponse.next()
}

export const config = {
  matcher: ['/', '/app/:path*', '/v2/:path*', '/login', '/signup', '/reset-password', '/verify-email'],
}
