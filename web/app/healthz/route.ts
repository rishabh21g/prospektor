/** Liveness for the orchestrator (docs/12-lld/web.md §5.4). */
export function GET() {
  return new Response('ok', { status: 200, headers: { 'Cache-Control': 'no-store' } })
}
