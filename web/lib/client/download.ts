/* Saving an export file (api-v2.md §11). The address is fetched, not navigated to, so a refusal
   (409 export_not_ready, 410 gone) is an error the screen can explain instead of raw JSON. */

import { errorFromResponse, unreachable } from '@/lib/api-error'
import { exportDownloadPath } from './resources'

/** The name in Content-Disposition, or the fallback. */
export function fileNameFrom(header: string | null, fallback: string): string {
  if (!header) return fallback
  const encoded = header.match(/filename\*=(?:UTF-8'')?([^;]+)/i)
  if (encoded) {
    try {
      return decodeURIComponent(encoded[1].trim().replace(/^"|"$/g, ''))
    } catch {
      return fallback
    }
  }
  const plain = header.match(/filename="?([^";]+)"?/i)
  return plain ? plain[1].trim() : fallback
}

function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export async function downloadExport(id: string, format: string): Promise<void> {
  const path = exportDownloadPath(id)
  let response: Response
  try {
    response = await fetch(path, { credentials: 'same-origin', cache: 'no-store', redirect: 'manual' })
  } catch {
    throw unreachable()
  }
  // A signed link on the object store's own origin: the browser follows it by navigation.
  if (response.type === 'opaqueredirect') {
    window.location.assign(path)
    return
  }
  if (!response.ok) throw await errorFromResponse(response)
  save(await response.blob(), fileNameFrom(response.headers.get('content-disposition'), `prospektor-${id}.${format}`))
}
