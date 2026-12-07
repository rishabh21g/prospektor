/* The mock backend (PROSPEKTOR_API_MOCK=1). The /api rewrite and server-side calls are pointed
   here in that mode, so the browser still calls /api/v2 exactly as it will in production.
   Without the flag every path answers 404. */

import { NextResponse, type NextRequest } from 'next/server'
import { mockEnabled, sessionCookieName } from '@/lib/config'
import * as catalog from '@/lib/mock/catalog'
import * as drafts from '@/lib/mock/drafts'
import * as integrations from '@/lib/mock/integrations'
import * as settings from '@/lib/mock/settings'
import * as sources from '@/lib/mock/sources'
import * as store from '@/lib/mock/store'
import * as world from '@/lib/mock/world'

const MAX_AGE = 30 * 24 * 60 * 60

let requests = 0

function requestId() {
  requests += 1
  return `req_01JMOCK${String(requests).padStart(8, '0')}`
}

function fail(error: store.MockError) {
  const id = requestId()
  const headers: Record<string, string> = { 'X-Request-Id': id }
  if (error.retryAfter) headers['Retry-After'] = String(error.retryAfter)
  return NextResponse.json(
    { error: { code: error.code, message: error.message, fields: error.fields ?? null, details: error.details ?? null, request_id: id } },
    { status: error.status, headers },
  )
}

function withSession(token: string, status: number) {
  const info = store.sessionInfo(token)
  const response = NextResponse.json(info, { status, headers: { 'X-Request-Id': requestId() } })
  response.cookies.set(sessionCookieName(), token, { path: '/', httpOnly: true, sameSite: 'lax', maxAge: MAX_AGE })
  response.cookies.set('pk_csrf', info.csrf_token, { path: '/', sameSite: 'lax', maxAge: MAX_AGE })
  return response
}

function cleared() {
  const response = new NextResponse(null, { status: 204 })
  response.cookies.set(sessionCookieName(), '', { path: '/', httpOnly: true, sameSite: 'lax', maxAge: 0 })
  response.cookies.set('pk_csrf', '', { path: '/', sameSite: 'lax', maxAge: 0 })
  return response
}

const ok = (body: unknown, status = 200) => NextResponse.json(body, { status, headers: { 'X-Request-Id': requestId() } })

/** An answer from the settings fixtures (lib/mock/settings.ts) as a response. */
function settled(answer: settings.Answer) {
  if (answer.signedOut) return cleared()
  return answer.status === 204 ? new NextResponse(null, { status: 204 }) : ok(answer.body, answer.status)
}

async function handle(request: NextRequest, path: string) {
  const token = request.cookies.get(sessionCookieName())?.value
  const route = `${request.method} /${path}`

  // The one multipart route (api-v2.md §14).
  const isUpload = route === 'POST /suppression/import'
  if (request.method !== 'GET') {
    const length = request.headers.get('content-length')
    const hasBody = length !== null && length !== '0'
    // As the API: JSON bodies only, and the session-bound header once a session exists (auth.md §7).
    if (hasBody && !isUpload && !(request.headers.get('content-type') ?? '').includes('application/json')) {
      throw new store.MockError(400, 'bad_request', 'Bodies must be JSON.')
    }
    const needsCsrf = !['auth/signup', 'auth/login', 'auth/password/forgot', 'auth/password/reset', 'auth/email/verify', 'auth/logout'].includes(path)
    if (needsCsrf && request.headers.get('x-csrf-token') !== store.sessionInfo(token).csrf_token) {
      throw new store.MockError(403, 'csrf_failed', 'This request could not be verified. Reload the page and try again.')
    }
  }
  if (isUpload) return settled(await settings.importFile(token, await request.formData()))
  const body = request.method === 'GET' ? {} : await request.json().catch(() => ({}))

  // Drafts (POST /leads/{id}/draft): its own block, so other routes can be added beside it.
  const drafting = route.match(/^POST \/leads\/([^/]+)\/draft$/)
  if (drafting) return ok(drafts.draft(token, decodeURIComponent(drafting[1]), body))
  // End of drafts.

  switch (route) {
    case 'GET /meta':
      return ok(store.meta())
    case 'POST /auth/signup':
      return withSession(store.signup(body), 201)
    case 'POST /auth/login':
      return withSession(store.login(body), 200)
    case 'POST /auth/logout':
      store.logout(token)
      return cleared()
    case 'GET /auth/session':
      return ok(store.sessionInfo(token))
    case 'POST /auth/switch-org':
      return ok(store.switchOrg(token, body.org_id))
    case 'POST /auth/password/forgot':
      return ok({}, 202)
    case 'POST /auth/password/reset':
      return withSession(store.resetPassword(body), 200)
    case 'POST /auth/email/verify':
      store.verifyEmail(token, body)
      return new NextResponse(null, { status: 204 })
    case 'POST /auth/email/resend':
      store.sessionInfo(token)
      if (store.emailMode() === 'off') throw new store.MockError(503, 'feature_unavailable', 'Email is not set up yet.')
      return ok({}, 202)
    case 'GET /credits':
      return ok(store.credits(token, world.reservedFor(store.caller(token))))
    default: {
      const answer = settings.handle(request.method, path, body, request.nextUrl.searchParams, token)
      if (answer) return settled(answer)
      const source = sources.handle(request.method, path, body, token)
      if (source) return settled(source)
      const sent = integrations.handle(request.method, path, body, request.nextUrl.searchParams, token, request.headers.get('idempotency-key'))
      // The one answer that is a redirect: the mock's stand-in for a tool's consent page.
      if (sent?.redirect) return NextResponse.redirect(new URL(sent.redirect, request.url), 302)
      return sent ? settled(sent) : journey(request, path, body, token)
    }
  }
}

/* "Start from your website" (POST /ai/icp-from-site): a job that moves by the clock, queued then
   running then done. Addresses with "robots", "blocked" or "refuse" in them fail with that reason. */
type MockIcpJob = { id: string; orgId: string; url: string; created: number; error: 'robots' | 'blocked' | 'model_refused' | null }
const icpHolder = globalThis as typeof globalThis & { __pkMockIcp?: { jobs: Map<string, MockIcpJob>; keys: Map<string, string> } }
const icp = (icpHolder.__pkMockIcp ??= { jobs: new Map(), keys: new Map() })
const PRIVATE_HOST = /^(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|0\.|\[?::1)/

function icpUrl(raw: unknown): string {
  const text = typeof raw === 'string' ? raw.trim() : ''
  let url: URL
  try {
    url = new URL(/^https?:\/\//i.test(text) ? text : `https://${text}`)
  } catch {
    throw new store.MockError(422, 'validation_failed', 'The request is not valid.', { url: 'Enter a website address, like example.com.' })
  }
  if (!text || !url.hostname.includes('.') || PRIVATE_HOST.test(url.hostname)) {
    throw new store.MockError(422, 'validation_failed', 'The request is not valid.', { url: 'That address is not a public website.' })
  }
  return `${url.protocol}//${url.hostname}${url.pathname === '/' ? '' : url.pathname}`
}

function icpView(job: MockIcpJob) {
  const age = Date.now() - job.created
  const status = age < 800 ? 'queued' : age < 3800 ? 'running' : job.error ? 'failed' : 'done'
  const host = new URL(job.url).hostname.replace(/^www\./, '')
  const done = status === 'done'
  return {
    id: job.id,
    status,
    url: job.url,
    created_at: new Date(job.created).toISOString(),
    finished_at: status === 'done' || status === 'failed' ? new Date(job.created + 3800).toISOString() : null,
    pages_read: status === 'queued' ? 0 : Math.min(4, Math.floor((age - 800) / 750) + 1),
    generated_by: done ? 'model' : null,
    error: status === 'failed' ? job.error : null,
    profile: done
      ? {
          product: `Online booking and reminders for clinics (${host})`,
          offer: 'Cut no-shows with text reminders and a booking page patients actually use.',
          target_categories: ['dentist', 'orthodontist'],
          target_regions: ['Austin', 'Leeds'],
          tone: 'warm and plain-spoken',
          disqualifiers: ['hospital groups', 'practices already on a booking platform'],
        }
      : null,
    icp: done
      ? 'Independent dental and orthodontic practices with one to five chairs.\nThey book by phone today and lose chair time to no-shows.\nThe owner answers their own email and decides quickly.'
      : null,
  }
}

function startIcp(caller: world.Caller, body: Record<string, unknown>, key: string | null) {
  const url = icpUrl(body.url)
  const replay = key ? icp.keys.get(`${caller.orgId}:${key}`) : undefined
  const existing = replay ? icp.jobs.get(replay) : undefined
  if (existing) return icpView(existing)
  const error = /robots/.test(url) ? 'robots' : /blocked/.test(url) ? 'blocked' : /refuse/.test(url) ? 'model_refused' : null
  const job: MockIcpJob = { id: store.nextId('icp'), orgId: caller.orgId, url, created: Date.now(), error }
  icp.jobs.set(job.id, job)
  if (key) icp.keys.set(`${caller.orgId}:${key}`, job.id)
  return icpView(job)
}

function icpJob(caller: world.Caller, id: string) {
  const job = icp.jobs.get(id)
  if (!job || job.orgId !== caller.orgId) throw new store.MockError(404, 'not_found', 'Not found.')
  return icpView(job)
}

const number = (value: string | null) => (value === null || value === '' ? null : Number(value))

/** Server-sent events for one search: the stored events after `after`, a snapshot, then live. */
function eventStream(request: NextRequest, caller: world.Caller, id: string) {
  const encoder = new TextEncoder()
  let after = Number(request.nextUrl.searchParams.get('after') ?? request.headers.get('last-event-id') ?? 0) || 0
  world.search(caller, id)
  let timer: ReturnType<typeof setInterval> | undefined
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      const send = (text: string) => controller.enqueue(encoder.encode(text))
      let ticks = 0
      const tick = () => {
        try {
          const { statuses, progress, end } = world.streamTick(caller, id, after)
          for (const event of statuses) {
            send(`id: ${event.seq}\nevent: status\ndata: ${JSON.stringify(event)}\n\n`)
            after = event.seq
          }
          // A snapshot on connect, then at most one a second.
          if (ticks % 2 === 0 || end) send(`event: progress\ndata: ${JSON.stringify(progress)}\n\n`)
          ticks += 1
          if (end) {
            send(`event: end\ndata: ${JSON.stringify(end)}\n\n`)
            clearInterval(timer)
            controller.close()
          }
        } catch {
          clearInterval(timer)
          controller.close()
        }
      }
      tick()
      timer = setInterval(tick, 500)
      request.signal.addEventListener('abort', () => {
        clearInterval(timer)
        try {
          controller.close()
        } catch {
          // Already closed by the end event.
        }
      })
    },
    cancel() {
      clearInterval(timer)
    },
  })
  return new Response(body, {
    headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store, no-transform', Connection: 'keep-alive', 'X-Accel-Buffering': 'no' },
  })
}

/** Searches, leads, categories, regions and exports (api-v2.md §7 to §11). */
function journey(request: NextRequest, path: string, body: Record<string, unknown>, token: string | undefined) {
  const caller = store.caller(token)
  const query = request.nextUrl.searchParams
  const key = request.headers.get('idempotency-key')
  const [group, id, action] = path.split('/')
  const route = `${request.method} ${group}${id ? '/:id' : ''}${action ? `/${action}` : ''}`

  if (path === 'searches/estimate' && request.method === 'POST') return ok(world.estimate(caller, body as never))
  if (path === 'categories/tree' && request.method === 'GET') return ok({ data: catalog.tree(query.get('parent')) })
  if (path === 'regions/resolve' && request.method === 'GET') return ok({ data: catalog.resolveRegions(query.get('q') ?? '', number(query.get('limit')) ?? 5) })
  if (path === 'leads/bulk' && request.method === 'POST') return ok(world.bulk(caller, body, key))
  if (path === 'ai/icp-from-site' && request.method === 'POST') {
    const job = startIcp(caller, body, key)
    const response = ok(job, 202)
    response.headers.set('Location', `/api/v2/ai/icp-from-site/${job.id}`)
    return response
  }
  if (group === 'ai' && id === 'icp-from-site' && action && request.method === 'GET') return ok(icpJob(caller, action))

  switch (route) {
    case 'GET searches':
      return ok(world.searches(caller, query))
    case 'POST searches': {
      const created = world.submit(caller, body as never, key)
      const response = ok(created, 202)
      response.headers.set('Location', `/api/v2/searches/${created.id}`)
      return response
    }
    case 'GET searches/:id':
      return ok(world.search(caller, id))
    case 'POST searches/:id/cancel':
      return ok(world.cancel(caller, id, body.keep_results !== false), 202)
    case 'GET searches/:id/events':
      return eventStream(request, caller, id)
    case 'GET searches/:id/leads':
      return ok(world.leads(caller, query, id))
    case 'GET leads':
      return ok(world.leads(caller, query))
    case 'GET leads/:id':
      return ok(world.lead(caller, id))
    case 'GET categories': {
      const [lat, lng] = [number(query.get('lat')), number(query.get('lng'))]
      const area = lat !== null && lng !== null ? { lat, lng, radiusKm: number(query.get('radius_km')) ?? 10 } : null
      return ok({ data: catalog.searchCategories(query.get('q') ?? '', number(query.get('limit')) ?? 10, area) })
    }
    case 'GET categories/:id':
      return ok(catalog.category(id))
    case 'GET exports':
      return ok(world.exports(caller, query))
    case 'POST exports':
      return ok(world.createExport(caller, body, key), 202)
    case 'GET exports/:id':
      return ok(world.getExport(caller, id))
    case 'GET exports/:id/download': {
      const file = world.download(caller, id)
      return new NextResponse(file.body, { headers: { 'Content-Type': file.type, 'Content-Disposition': `attachment; filename="${file.filename}"` } })
    }
    default:
      throw new store.MockError(404, 'not_found', 'Not found.')
  }
}

async function respond(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  if (!mockEnabled()) return new NextResponse(null, { status: 404 })
  const { path } = await context.params
  try {
    return await handle(request, path.join('/'))
  } catch (error) {
    if (error instanceof store.MockError) return fail(error)
    throw error
  }
}

export { respond as GET, respond as POST, respond as PUT, respond as PATCH, respond as DELETE }
