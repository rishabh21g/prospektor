/* MapLibre's worker, served from this origin. The library finds its worker beside its own
   file, which a bundler moves; map-canvas.tsx points it here instead (setWorkerUrl). The files
   come from the installed package, so the worker always matches the bundled library. */

import { readFile } from 'node:fs/promises'
import path from 'node:path'

const FILES = new Set(['maplibre-gl-worker.mjs', 'maplibre-gl-shared.mjs'])

export async function GET(_request: Request, context: { params: Promise<{ file: string }> }) {
  const { file } = await context.params
  if (!FILES.has(file)) return new Response(null, { status: 404 })
  try {
    const body = await readFile(path.join(process.cwd(), 'node_modules', 'maplibre-gl', 'dist', file))
    return new Response(new Uint8Array(body), {
      headers: { 'Content-Type': 'text/javascript; charset=utf-8', 'Cache-Control': 'public, max-age=86400', 'X-Content-Type-Options': 'nosniff' },
    })
  } catch {
    return new Response(null, { status: 404 })
  }
}
