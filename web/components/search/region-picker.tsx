'use client'

import { useMemo, useRef, useState } from 'react'
import { MapPin } from '@phosphor-icons/react'
import { Badge } from '@/components/wensity/badge'
import { Button } from '@/components/wensity/button'
import { Combobox, type ComboboxOption } from '@/components/wensity/combobox'
import { Input } from '@/components/wensity/input'
import { Slider } from '@/components/wensity/slider'
import { ApiError } from '@/lib/api-error'
import { useDebounced, useRegionSearch } from '@/lib/client/queries/search'
import { shortPlace, type DistanceUnit } from '@/lib/format'
import { clampRadius, coversLittleOf, isLargeArea, KM_PER_MILE, MAX_RADIUS_KM, MIN_RADIUS_KM } from '@/lib/geo'
import type { SearchDraft } from '@/lib/search-draft'
import type { RegionMatch } from '@/lib/types/api'
import { enterPicksFirst } from './category-picker'
import { fieldFrame } from './field'

interface Props {
  draft: SearchDraft
  onPlace: (match: RegionMatch) => void
  onClear: () => void
  onRadius: (km: number) => void
  onWholeArea: (whole: boolean) => void
  /** The chosen place as the geocoder described it, when known: decides whether "whole area" is offered. */
  chosen: RegionMatch | null
  unit: DistanceUnit
  disabled?: boolean
  error?: string
  labelId: string
}

// The place types that are areas. A place the geocoder alone resolved has no type (`kind` is null);
// every named place has a bounding box, so an untyped place is offered as an area too.
const AREA_KINDS = new Set(['administrative', 'county', 'state', 'region', 'city', 'town', 'district', 'locality', 'country'])
// What a suggestion is, said beside its name: it tells the city of Delhi from the state.
const KIND_WORDS: Record<string, string> = { city: 'city', district: 'district', locality: 'locality', county: 'county', state: 'state', country: 'country', administrative: 'area' }

/* Above this the area's place data is large enough that fetching it, once, takes minutes. */
const SLOW_RADIUS_KM = 30

/** A place from the backend's geocoder and a radius; the map beside it shows the same two things. */
export function RegionPicker({ draft, onPlace, onClear, onRadius, onWholeArea, chosen, unit, disabled, error, labelId }: Props) {
  const [typed, setTyped] = useState('')
  const field = useRef<HTMLDivElement>(null)
  const q = useDebounced(typed, 300)
  // Once a place is chosen the field holds its name; that is not a new question.
  const asking = q.trim() !== draft.place ? q : ''
  const found = useRegionSearch(asking)
  const notFound = found.error instanceof ApiError && found.error.code === 'region_not_found'

  const options = useMemo(() => {
    const list: ComboboxOption[] = (found.data ?? []).map((match) => ({ value: match.name, label: match.name, description: match.kind ? KIND_WORDS[match.kind] : undefined }))
    return list
  }, [found.data])

  function pick(name: string) {
    if (!name) return
    const match = found.data?.find((entry) => entry.name === name)
    if (match) onPlace(match)
  }

  const typing = typed.trim().length > 0 && typed.trim() !== draft.place
  const empty = !typing || typed.trim().length < 3 ? 'Type a town or city. At least three letters.' : notFound ? `We could not find a place called "${q.trim()}".` : found.isError ? 'Places could not be looked up. Try again.' : 'Looking…'
  const shown = unit === 'mi' ? Math.round(draft.radiusKm / KM_PER_MILE) : draft.radiusKm
  const fromShown = (value: number) => clampRadius(unit === 'mi' ? value * KM_PER_MILE : value)
  const offersArea = chosen !== null && chosen.name === draft.place && (!chosen.kind || AREA_KINDS.has(chosen.kind)) && !draft.moved

  // A state or country with a small circle on its middle finds almost nothing: say so before the search is paid for.
  const coversLittle = offersArea && !draft.wholeArea && chosen !== null && coversLittleOf(chosen.bbox, [chosen.lng, chosen.lat], draft.radiusKm)
  // A whole state or country is slow to search, so it is never the suggestion: a town or city is.
  const large = offersArea && chosen !== null && isLargeArea(chosen.bbox)
  const short = shortPlace(draft.place)

  return (
    <div className="space-y-3">
      {draft.place ? (
        <Badge variant="outline" size="md" onRemove={onClear} removeLabel={`Remove ${draft.place}`} className="type-strong max-w-full border-line-strong bg-paper-raised">
          <span className="truncate">{!draft.moved ? draft.place : draft.place === 'Chosen point' ? 'A point on the map' : `A point near ${shortPlace(draft.place)}`}</span>
        </Badge>
      ) : null}
      <div ref={field} onKeyDownCapture={(event) => enterPicksFirst(event, typing ? found.data?.[0]?.name : undefined, pick)}>
      <Combobox
        // A fresh field once a place is chosen: the list closes and the field shows the place.
        key={draft.place}
        aria-describedby={labelId}
        options={options}
        value=""
        onValueChange={(next) => pick(String(next))}
        onSearchChange={setTyped}
        filter={false}
        loading={typing && (found.isFetching || typed !== q)}
        disabled={disabled}
        error={error}
        placeholder={draft.place ? 'Change the place' : 'A town or city'}
        emptyMessage={empty}
        leadingIcon={<MapPin aria-hidden="true" className="text-ink-2" />}
        comboboxSize="lg"
        triggerClassName={fieldFrame(error)}
      />
      </div>

      {draft.place ? (
        <div className="space-y-3">
          {draft.moved ? <p className="type-hint text-ink-2">The centre was moved on the map, so this searches around that point.</p> : null}
          {draft.wholeArea ? (
            <p className="text-ink-2">
              Searching all of {short}.{large ? ' An area this large takes a long time to search. A town or city in it is much quicker.' : ''}
            </p>
          ) : (
            <div className="flex items-end gap-3">
              <div className="min-w-0 flex-1">
                <Slider
                  label={`Radius in ${unit}`}
                  value={shown}
                  min={MIN_RADIUS_KM}
                  max={unit === 'mi' ? Math.floor(MAX_RADIUS_KM / KM_PER_MILE) : MAX_RADIUS_KM}
                  step={1}
                  size="sm"
                  onValueChange={(value) => onRadius(fromShown(value))}
                />
              </div>
              <div className="flex items-center gap-2">
                <Input
                  type="number"
                  inputMode="numeric"
                  aria-label={`Radius in ${unit}`}
                  min={1}
                  max={100}
                  value={String(shown)}
                  onChange={(event) => {
                    const value = Number(event.target.value)
                    if (Number.isFinite(value) && value >= 1) onRadius(fromShown(value))
                  }}
                  className="w-20"
                  inputClassName="font-mono tabular max-sm:text-base"
                />
                <span className="font-mono text-xs text-ink-2">{unit}</span>
              </div>
            </div>
          )}
          {!draft.wholeArea && draft.radiusKm > SLOW_RADIUS_KM ? (
            <p role="status" className="type-hint text-ink-2">
              The first search of an area this wide takes several minutes while we fetch its data. {Math.round(SLOW_RADIUS_KM / (unit === 'mi' ? KM_PER_MILE : 1))} {unit} or less usually takes under a minute.
            </p>
          ) : null}
          {coversLittle ? (
            <div className="space-y-2">
              <p role="status" className="text-ink">
                {shown} {unit} reaches only the middle of {short}
                {large ? ', which may hold very few businesses. Choose a town or city there.' : '. Choose a town or city there, or search the whole area.'}
              </p>
              <Button variant="outline" size="sm" onClick={() => field.current?.querySelector('input')?.focus()} className="rounded-full">
                Choose a town or city
              </Button>
            </div>
          ) : null}
          {offersArea || draft.wholeArea ? (
            <Button variant="link" size="sm" onClick={() => onWholeArea(!draft.wholeArea)} className="px-0 text-ink-2 underline decoration-line-strong underline-offset-4 hover:text-ink hover:decoration-flag">
              {draft.wholeArea ? 'Search a radius instead' : `Search all of ${short} instead of a radius${large ? ' (slow for an area this large)' : ''}`}
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
