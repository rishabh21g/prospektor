'use client'

/* The map canvas: the only file that imports maplibre-gl (ADR-0008). It draws the basemap,
   the search area, the preview dots and the pins. Everything around it comes from the three
   component sources. Colours are read from the style file's metadata, not written here. */

import { useEffect, useRef } from 'react'
import { Map as MapLibre, Marker, setWorkerUrl, type GeoJSONSource, type StyleSpecification } from 'maplibre-gl'
import 'maplibre-gl/dist/maplibre-gl.css'
import { Minus, Plus } from '@phosphor-icons/react'
import { Button } from '@/components/wensity/button'
import { distance, type DistanceUnit } from '@/lib/format'
import { circleBounds, circleRing, clampRadius, destination, haversineKm, type LngLat } from '@/lib/geo'

export interface MapPin {
  id: string
  lng: number
  lat: number
}

export interface MapCanvasProps {
  theme: 'light' | 'dark'
  /** Replaces the tile source named in the style file (PROSPEKTOR_MAP_TILES_URL). */
  tilesUrl?: string | null
  center: LngLat | null
  /** Null with a `bbox` draws the whole area as its bounding box. */
  radiusKm: number | null
  bbox?: [number, number, number, number] | null
  unit?: DistanceUnit
  /** The centre and the radius handle can be dragged, and a click sets the centre. */
  editable?: boolean
  onCenterChange?: (center: LngLat) => void
  onRadiusChange?: (km: number) => void
  /** Where matching businesses are, before the search: faint, not clickable. */
  preview?: LngLat[]
  pins?: MapPin[]
  focusId?: string | null
  onPinClick?: (id: string) => void
  onPinHover?: (id: string | null) => void
  onFail: () => void
  label: string
}

// The worker is served by app/map-lib; a bundler would otherwise leave the library looking beside its own chunk.
if (typeof window !== 'undefined') setWorkerUrl('/map-lib/maplibre-gl-worker.mjs')

const CLUSTER_ABOVE = 500
const EMPTY = { type: 'FeatureCollection' as const, features: [] }

const points = (list: { id?: string; at: LngLat }[]) => ({
  type: 'FeatureCollection' as const,
  features: list.map(({ id, at }) => ({ type: 'Feature' as const, properties: { id: id ?? '' }, geometry: { type: 'Point' as const, coordinates: at } })),
})

function areaShape(center: LngLat | null, radiusKm: number | null, bbox: MapCanvasProps['bbox']) {
  let ring: LngLat[] | null = null
  if (center && radiusKm !== null) ring = circleRing(center, radiusKm)
  else if (bbox) ring = [[bbox[0], bbox[1]], [bbox[2], bbox[1]], [bbox[2], bbox[3]], [bbox[0], bbox[3]], [bbox[0], bbox[1]]]
  if (!ring) return EMPTY
  return { type: 'FeatureCollection' as const, features: [{ type: 'Feature' as const, properties: {}, geometry: { type: 'Polygon' as const, coordinates: [ring] } }] }
}

async function loadStyle(theme: string, tilesUrl: string | null | undefined): Promise<StyleSpecification> {
  const response = await fetch(`/map/style-${theme}.json`)
  if (!response.ok) throw new Error('The map style could not be loaded.')
  const style = (await response.json()) as StyleSpecification
  const source = style.sources.openmaptiles
  if (tilesUrl && source && source.type === 'vector') source.url = tilesUrl
  return style
}

const reducedMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

function dot(className: string, label: string) {
  const element = document.createElement('div')
  element.className = className
  element.setAttribute('aria-label', label)
  return element
}

/** One writer per thing drawn, so a hovered row does not re-send every pin to the map's worker. */
interface Sync {
  area(): void
  preview(): void
  pins(): void
  focus(): void
}

const IDLE: Sync = { area() {}, preview() {}, pins() {}, focus() {} }

export default function MapCanvas(props: MapCanvasProps) {
  const container = useRef<HTMLDivElement>(null)
  const mapRef = useRef<MapLibre | null>(null)
  const latest = useRef(props)
  const ready = useRef(false)
  const clustered = useRef(false)
  const markers = useRef<{ centre: Marker; handle: Marker; label: HTMLSpanElement } | null>(null)
  const dragging = useRef(false)
  const fitted = useRef('')
  const syncRef = useRef<Sync>(IDLE)

  useEffect(() => {
    latest.current = props
  })

  useEffect(() => {
    let cancelled = false
    let created: MapLibre | null = null

    function addPins(current: MapLibre, cluster: boolean, colours: Record<string, string>) {
      for (const id of ['pins-count', 'pins-cluster', 'pins']) if (current.getLayer(id)) current.removeLayer(id)
      if (current.getSource('pins')) current.removeSource('pins')
      current.addSource('pins', { type: 'geojson', data: EMPTY, cluster, clusterRadius: 36, clusterMaxZoom: 13 })
      current.addLayer({
        id: 'pins', type: 'circle', source: 'pins', filter: ['!', ['has', 'point_count']],
        paint: { 'circle-radius': 3.5, 'circle-color': colours.flag, 'circle-stroke-width': 1.5, 'circle-stroke-color': colours.paper },
      }, 'focus')
      current.addLayer({
        id: 'pins-cluster', type: 'circle', source: 'pins', filter: ['has', 'point_count'],
        paint: { 'circle-radius': ['step', ['get', 'point_count'], 11, 25, 14, 100, 18], 'circle-color': colours.paper, 'circle-stroke-width': 2, 'circle-stroke-color': colours.flag },
      }, 'focus')
      current.addLayer({
        id: 'pins-count', type: 'symbol', source: 'pins', filter: ['has', 'point_count'],
        layout: { 'text-field': ['get', 'point_count_abbreviated'], 'text-font': ['Noto Sans Regular'], 'text-size': 11, 'text-allow-overlap': true },
        paint: { 'text-color': colours.ink },
      }, 'focus')
      clustered.current = cluster
    }

    function addOverlays(current: MapLibre) {
      const meta = (current.getStyle().metadata ?? {}) as Record<string, string>
      const colours = { ink: meta['pk:ink'], ink3: meta['pk:ink-3'], flag: meta['pk:flag'], paper: meta['pk:paper'] }
      current.addSource('area', { type: 'geojson', data: EMPTY })
      current.addSource('preview', { type: 'geojson', data: EMPTY })
      current.addSource('focus', { type: 'geojson', data: EMPTY })
      current.addLayer({ id: 'area-fill', type: 'fill', source: 'area', paint: { 'fill-color': colours.ink, 'fill-opacity': 0.06 } })
      current.addLayer({ id: 'area-line', type: 'line', source: 'area', paint: { 'line-color': colours.ink, 'line-width': 1.5, 'line-dasharray': [3, 2] } })
      current.addLayer({ id: 'preview', type: 'circle', source: 'preview', paint: { 'circle-radius': 2, 'circle-color': colours.ink3, 'circle-opacity': 0.55 } })
      current.addLayer({ id: 'focus', type: 'circle', source: 'focus', paint: { 'circle-radius': 8, 'circle-color': colours.flag, 'circle-stroke-width': 2, 'circle-stroke-color': colours.ink } })
      addPins(current, (latest.current.pins?.length ?? 0) > CLUSTER_ABOVE, colours)
      ready.current = true
      for (const draw of Object.values(sync)) draw()
    }

    const drawn = () => (ready.current ? mapRef.current : null)

    function syncPreview() {
      const current = drawn()
      if (!current) return
      ;(current.getSource('preview') as GeoJSONSource).setData(points((latest.current.preview ?? []).map((at) => ({ at }))))
    }

    function syncPins() {
      const current = drawn()
      if (!current) return
      const { pins = [] } = latest.current
      const wantCluster = pins.length > CLUSTER_ABOVE
      if (wantCluster !== clustered.current) {
        const meta = (current.getStyle().metadata ?? {}) as Record<string, string>
        addPins(current, wantCluster, { ink: meta['pk:ink'], flag: meta['pk:flag'], paper: meta['pk:paper'] })
      }
      ;(current.getSource('pins') as GeoJSONSource).setData(points(pins.map((pin) => ({ id: pin.id, at: [pin.lng, pin.lat] }))))
    }

    function syncFocus() {
      const current = drawn()
      if (!current) return
      const { pins = [], focusId } = latest.current
      const focus = focusId ? pins.find((pin) => pin.id === focusId) : undefined
      ;(current.getSource('focus') as GeoJSONSource).setData(points(focus ? [{ id: focus.id, at: [focus.lng, focus.lat] }] : []))
    }

    function syncArea() {
      const current = drawn()
      if (!current) return
      const { center, radiusKm, bbox, editable, unit } = latest.current
      ;(current.getSource('area') as GeoJSONSource).setData(areaShape(center, radiusKm, bbox))

      const held = markers.current
      if (held) {
        if (center) {
          held.centre.setLngLat(center).addTo(current)
          held.centre.setDraggable(Boolean(editable))
          if (radiusKm !== null && editable) {
            if (!dragging.current) held.handle.setLngLat(destination(center, radiusKm, 90))
            held.handle.addTo(current)
            held.label.textContent = distance(radiusKm, unit)
          } else held.handle.remove()
        } else {
          held.centre.remove()
          held.handle.remove()
        }
      }

      // Move to the area when it changes, but never while the person is dragging it.
      const bounds = center && radiusKm !== null ? circleBounds(center, radiusKm) : (bbox ?? null)
      const key = bounds ? bounds.map((value) => value.toFixed(4)).join(',') : ''
      if (bounds && key !== fitted.current && !dragging.current) {
        const first = fitted.current === ''
        fitted.current = key
        current.fitBounds([[bounds[0], bounds[1]], [bounds[2], bounds[3]]], { padding: 56, duration: first || reducedMotion() ? 0 : 600, maxZoom: 15 })
      }
    }
    const sync: Sync = { area: syncArea, preview: syncPreview, pins: syncPins, focus: syncFocus }
    syncRef.current = sync

    loadStyle(props.theme, props.tilesUrl)
      .then((style) => {
        if (cancelled || !container.current) return
        const start = latest.current.center ?? [0, 20]
        const map = new MapLibre({ container: container.current, style, center: start, zoom: latest.current.center ? 10 : 1.2, attributionControl: { compact: true }, dragRotate: false, pitchWithRotate: false })
        created = map
        mapRef.current = map
        map.touchZoomRotate.disableRotation()
        map.keyboard.enable()

        const centre = new Marker({ element: dot('size-3 rounded-full border-2 border-paper bg-ink', 'Centre of the search') })
        const handleElement = dot('flex cursor-ew-resize items-center gap-1.5', 'Radius handle')
        const knob = document.createElement('span')
        knob.className = 'block size-3.5 rounded-full border-2 border-ink bg-paper'
        const label = document.createElement('span')
        label.className = 'font-mono text-[11px] tabular rounded-full bg-ink px-2 py-0.5 text-paper'
        handleElement.append(knob, label)
        const handle = new Marker({ element: handleElement, draggable: true, anchor: 'left', offset: [-7, 0] })
        markers.current = { centre, handle, label }

        centre.on('dragstart', () => (dragging.current = true))
        centre.on('dragend', () => {
          dragging.current = false
          const at = centre.getLngLat()
          latest.current.onCenterChange?.([at.lng, at.lat])
        })
        handle.on('dragstart', () => (dragging.current = true))
        handle.on('drag', () => {
          const origin = latest.current.center
          if (!origin) return
          const at = handle.getLngLat()
          latest.current.onRadiusChange?.(clampRadius(haversineKm(origin, [at.lng, at.lat])))
        })
        handle.on('dragend', () => {
          dragging.current = false
          syncArea()
        })

        map.on('style.load', () => addOverlays(map))
        map.on('click', (event) => {
          const hit = map.getLayer('pins') ? map.queryRenderedFeatures(event.point, { layers: ['pins', 'pins-cluster'] })[0] : undefined
          if (hit?.properties?.cluster) {
            map.easeTo({ center: event.lngLat, zoom: map.getZoom() + 2, duration: reducedMotion() ? 0 : 300 })
            return
          }
          if (hit?.properties?.id) latest.current.onPinClick?.(String(hit.properties.id))
          else if (latest.current.editable) latest.current.onCenterChange?.([event.lngLat.lng, event.lngLat.lat])
        })
        map.on('mousemove', (event) => {
          if (!map.getLayer('pins') || !latest.current.onPinHover) return
          const hit = map.queryRenderedFeatures(event.point, { layers: ['pins'] })[0]
          map.getCanvas().style.cursor = hit ? 'pointer' : ''
          latest.current.onPinHover(hit?.properties?.id ? String(hit.properties.id) : null)
        })
        // Tiles failing one by one is not fatal; no style or no WebGL context is.
        map.on('webglcontextlost', () => latest.current.onFail())
      })
      .catch(() => {
        if (!cancelled) latest.current.onFail()
      })

    return () => {
      cancelled = true
      syncRef.current = IDLE
      ready.current = false
      markers.current = null
      mapRef.current = null
      fitted.current = ''
      created?.remove()
    }
    // The map is created once; props reach it through `latest` and the effects below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // The theme swaps the style; the overlays are added again when it has loaded.
  const firstTheme = useRef(props.theme)
  useEffect(() => {
    if (firstTheme.current === props.theme) return
    firstTheme.current = props.theme
    const map = mapRef.current
    if (!map) return
    ready.current = false
    loadStyle(props.theme, props.tilesUrl).then((style) => mapRef.current?.setStyle(style), () => {})
  }, [props.theme, props.tilesUrl])

  // Compared by value: a parent that builds a new [lng, lat] on every render changes nothing here.
  const [lng, lat] = props.center ?? [null, null]
  const box = props.bbox?.join(',') ?? ''
  useEffect(() => syncRef.current.area(), [lng, lat, box, props.radiusKm, props.editable, props.unit])
  useEffect(() => syncRef.current.preview(), [props.preview])
  useEffect(() => {
    syncRef.current.pins()
    syncRef.current.focus()
  }, [props.pins])
  useEffect(() => syncRef.current.focus(), [props.focusId])

  const zoom = (by: number) => mapRef.current?.easeTo({ zoom: mapRef.current.getZoom() + by, duration: reducedMotion() ? 0 : 200 })

  return (
    <div className="relative size-full">
      <div ref={container} role="application" aria-label={props.label} className="size-full" />
      <div className="absolute right-3 top-3 flex flex-col gap-1">
        <Button variant="outline" size="icon" onClick={() => zoom(1)} aria-label="Zoom in" className="rounded-full bg-paper-raised">
          <Plus aria-hidden="true" />
        </Button>
        <Button variant="outline" size="icon" onClick={() => zoom(-1)} aria-label="Zoom out" className="rounded-full bg-paper-raised">
          <Minus aria-hidden="true" />
        </Button>
      </div>
    </div>
  )
}
