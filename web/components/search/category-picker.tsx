'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { useQueries } from '@tanstack/react-query'
import { Badge } from '@/components/wensity/badge'
import { Button } from '@/components/wensity/button'
import { Combobox, type ComboboxOption } from '@/components/wensity/combobox'
import { searchCategories } from '@/lib/client/resources'
import { useCategoryLabels, useCategorySearch, useDebounced, useOrgId } from '@/lib/client/queries/search'
import { count, pathWords } from '@/lib/format'
import { MAX_CATEGORIES } from '@/lib/search-draft'
import { CategoryBrowser } from './category-browser'
import { fieldFrame } from './field'

/** Words, not ids: each is looked up in the real category list, so nothing here can go stale.
    Singular, as the list's own names and aliases are: "dentist" is an alias, "dentists" only a near miss. */
const STARTER_WORDS = ['dentist', 'plumbing', 'electrician', 'law firm', 'hair salon', 'restaurant']

/**
 * Enter takes the first result when none is highlighted. Results arrive after the last
 * keystroke, and the list only highlights one on a keystroke.
 */
export function enterPicksFirst(event: React.KeyboardEvent, first: string | undefined, pick: (value: string) => void) {
  if (event.key !== 'Enter' || !(event.target instanceof HTMLInputElement)) return
  if (document.querySelector('[role="option"][data-highlighted]')) return
  event.preventDefault()
  event.stopPropagation()
  if (first) pick(first)
}

interface Props {
  value: string[]
  onChange: (ids: string[]) => void
  /** The organisation's most used categories, most used first. */
  frequent: string[]
  /** Once a place is chosen, options show roughly how many there are in it. */
  area: { lat: number; lng: number; radius_km: number | null } | null
  error?: string
  labelId: string
}

/** A category can only be picked from the list, so a search can never fail on an unknown word. */
export function CategoryPicker({ value, onChange, frequent, area, error, labelId }: Props) {
  const orgId = useOrgId()
  const [typed, setTyped] = useState('')
  const [browsing, setBrowsing] = useState(false)
  const [round, setRound] = useState(0)
  const holder = useRef<HTMLDivElement>(null)
  const q = useDebounced(typed, 200)
  const found = useCategorySearch(q, area)
  const labels = useCategoryLabels(value)
  const full = value.length >= MAX_CATEGORIES

  const starters = useQueries({
    queries: (frequent.length ? [] : STARTER_WORDS).map((word) => ({
      queryKey: ['categories', orgId, { q: word, area: null }],
      queryFn: ({ signal }: { signal: AbortSignal }) => searchCategories({ q: word, limit: 1 }, signal).then((page) => page.data),
      staleTime: 10 * 60_000,
    })),
    combine: (results) => results.flatMap((result) => (result.data?.[0] ? [{ id: result.data[0].id, label: result.data[0].label }] : [])),
  })
  const frequentLabels = useCategoryLabels(frequent)
  const suggestions = (frequent.length ? frequent.map((id, index) => ({ id, label: frequentLabels[index] })) : starters).filter((item) => !value.includes(item.id)).slice(0, 6)

  const matches = useMemo(() => (q.trim() ? (found.data ?? []).filter((item) => !value.includes(item.id)) : []), [found.data, q, value])
  const onlyClose = matches.length > 0 && matches.every((item) => item.match === 'fuzzy')
  const options: ComboboxOption[] = matches.map((item) => ({
    value: item.id,
    label: item.label,
    description: [pathWords(item.path, item.id), typeof item.approx_count === 'number' ? `about ${count(item.approx_count)}` : ''].filter(Boolean).join(' · '),
  }))

  function add(id: string) {
    if (!id || value.includes(id) || full) return
    onChange([...value, id])
    setTyped('')
    // A fresh field for the next category; keep the keyboard where it was.
    setRound((n) => n + 1)
  }

  const picked = useRef(0)
  useEffect(() => {
    if (round === picked.current) return
    picked.current = round
    holder.current?.querySelector('input')?.focus()
  }, [round])

  const searching = typed.trim() !== '' && (found.isFetching || typed !== q)
  const empty = q.trim() && !searching && matches.length === 0 ? `Nothing matches "${q.trim()}".` : typed.trim() ? 'Searching…' : 'Type a kind of business, for example "dentists".'

  return (
    <div className="space-y-3">
      {value.length > 0 ? (
        <ul aria-label="Chosen kinds of business" className="flex flex-wrap gap-2">
          {value.map((id, index) => (
            <li key={id}>
              <Badge variant="outline" size="md" onRemove={() => onChange(value.filter((other) => other !== id))} removeLabel={`Remove ${labels[index]}`} className="type-strong border-line-strong bg-paper-raised">
                {labels[index]}
              </Badge>
            </li>
          ))}
        </ul>
      ) : null}

      <div ref={holder} onKeyDownCapture={(event) => enterPicksFirst(event, matches[0]?.id, add)}>
        <Combobox
          key={round}
          aria-describedby={labelId}
          options={options}
          value=""
          onValueChange={(next) => add(String(next))}
          onSearchChange={setTyped}
          filter={false}
          loading={searching}
          disabled={full}
          error={error}
          placeholder={full ? `That is the most for one search (${MAX_CATEGORIES}).` : value.length ? 'Add another kind of business' : 'Dentists, plumbers, law firms…'}
          emptyMessage={empty}
          comboboxSize="lg"
          triggerClassName={fieldFrame(error)}
        />
      </div>

      {onlyClose && typed.trim() ? (
        <p className="type-hint text-ink-2" role="status">
          Nothing is called &ldquo;{q.trim()}&rdquo;. The closest are listed.
        </p>
      ) : null}

      {!full ? (
        <div className="flex flex-wrap items-center gap-2">
          {value.length === 0
            ? suggestions.map((item) => (
                <Button key={item.id} variant="outline" size="sm" onClick={() => add(item.id)} className="rounded-full border-line-strong text-ink-2 hover:border-flag hover:bg-transparent hover:text-ink">
                  {item.label}
                </Button>
              ))
            : null}
          <Button variant="link" size="sm" onClick={() => setBrowsing(true)} className="ml-1 px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
            Browse all categories
          </Button>
        </div>
      ) : null}

      <CategoryBrowser open={browsing} onOpenChange={setBrowsing} chosen={value} onPick={add} />
    </div>
  )
}
