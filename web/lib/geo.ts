/* Distances on the map (components.md §4): the radius circle, its handle, and how far a lead is. */

export type LngLat = [number, number]

const EARTH_KM = 6371.0088
export const KM_PER_MILE = 1.609344
export const MIN_RADIUS_KM = 1
export const MAX_RADIUS_KM = 100

const rad = (degrees: number) => (degrees * Math.PI) / 180
const deg = (radians: number) => (radians * 180) / Math.PI

export function haversineKm(a: LngLat, b: LngLat): number {
  const dLat = rad(b[1] - a[1])
  const dLng = rad(b[0] - a[0])
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(rad(a[1])) * Math.cos(rad(b[1])) * Math.sin(dLng / 2) ** 2
  return 2 * EARTH_KM * Math.asin(Math.min(1, Math.sqrt(h)))
}

/** The point `km` away from `from` on a compass bearing (0 = north, 90 = east). */
export function destination(from: LngLat, km: number, bearing: number): LngLat {
  const d = km / EARTH_KM
  const lat1 = rad(from[1])
  const lat2 = Math.asin(Math.sin(lat1) * Math.cos(d) + Math.cos(lat1) * Math.sin(d) * Math.cos(rad(bearing)))
  const lng2 = rad(from[0]) + Math.atan2(Math.sin(rad(bearing)) * Math.sin(d) * Math.cos(lat1), Math.cos(d) - Math.sin(lat1) * Math.sin(lat2))
  return [((deg(lng2) + 540) % 360) - 180, deg(lat2)]
}

/** A closed ring of `steps` points around `center`, for a GeoJSON polygon. */
export function circleRing(center: LngLat, km: number, steps = 64): LngLat[] {
  const ring: LngLat[] = []
  for (let index = 0; index < steps; index += 1) ring.push(destination(center, km, (index * 360) / steps))
  ring.push(ring[0])
  return ring
}

/** west, south, east, north of the circle, for fitting the map to it. */
export function circleBounds(center: LngLat, km: number): [number, number, number, number] {
  return [destination(center, km, 270)[0], destination(center, km, 180)[1], destination(center, km, 90)[0], destination(center, km, 0)[1]]
}

export const clampRadius = (km: number) => Math.min(MAX_RADIUS_KM, Math.max(MIN_RADIUS_KM, Math.round(km)))

/** "lat, lng" typed into the place field. */
export function parseLatLng(text: string): { lat: number; lng: number } | null {
  const match = text.trim().match(/^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$/)
  if (!match) return null
  const lat = Number(match[1])
  const lng = Number(match[2])
  return Math.abs(lat) <= 90 && Math.abs(lng) <= 180 ? { lat, lng } : null
}

/** Whether a circle of `km` around `center` leaves most of the box outside it: the box reaches over three radii away. */
export function coversLittleOf(bbox: [number, number, number, number], center: LngLat, km: number): boolean {
  const [west, south, east, north] = bbox
  const corners: LngLat[] = [[west, south], [west, north], [east, south], [east, north]]
  return Math.max(...corners.map((corner) => haversineKm(center, corner))) > 3 * km
}

/** A bounding box this far corner to corner is a state, a province or a country, not a town. */
export const LARGE_AREA_KM = 250

/** Whether the box is too large to be searched whole in reasonable time: its diagonal passes `LARGE_AREA_KM`. */
export function isLargeArea(bbox: [number, number, number, number]): boolean {
  const [west, south, east, north] = bbox
  return haversineKm([west, south], [east, north]) > LARGE_AREA_KM
}
