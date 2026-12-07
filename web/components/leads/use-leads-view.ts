'use client'

import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'next/navigation'
import { viewFromQuery, viewKey, viewToQuery, type LeadsView } from '@/lib/filters'

function write(query: URLSearchParams, push: boolean) {
  const text = query.toString()
  const url = `${window.location.pathname}${text ? `?${text}` : ''}`
  if (push) window.history.pushState(null, '', url)
  else window.history.replaceState(null, '', url)
}

/** The table's filter, sort and open lead, kept in the address so a view can be linked and reloaded. */
export function useLeadsView() {
  const params = useSearchParams()
  const text = params.toString()
  const parsed = useMemo(() => viewFromQuery(new URLSearchParams(text)), [text])
  const key = viewKey(parsed)
  // A stable object while the view is the same, so queries and memoised rows do not churn.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const view = useMemo(() => parsed, [key])
  const leadId = params.get('lead')

  const setView = useCallback((next: LeadsView) => write(viewToQuery(next, new URLSearchParams(window.location.search)), false), [])

  // Opening adds a history entry, so the back button closes the sheet.
  const openLead = useCallback((id: string, replace = false) => {
    const query = new URLSearchParams(window.location.search)
    const stepping = query.has('lead')
    query.set('lead', id)
    write(query, !stepping && !replace)
  }, [])

  const closeLead = useCallback(() => {
    const query = new URLSearchParams(window.location.search)
    query.delete('lead')
    write(query, false)
  }, [])

  return { view, key, setView, leadId, openLead, closeLead }
}
