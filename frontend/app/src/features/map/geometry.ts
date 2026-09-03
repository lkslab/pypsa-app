/**
 * Plane geometry for the lasso tool, point-in-polygon and the payload's bounds.
 * Works in the map's lng/lat plane, not screen pixels, so it composes with
 * whatever projection MapView applies before calling in.
 */

import type { MapGeoResponse } from "@/lib/api/client"

export type LngLat = [number, number]

/** Whether `p` lies inside `poly`, by ray casting (even-odd rule). */
export function pointInPolygon(p: LngLat, poly: LngLat[]): boolean {
  const [px, py] = p
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i]
    const [xj, yj] = poly[j]
    const crosses = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi
    if (crosses) inside = !inside
  }
  return inside
}

/** Names of the locations of `geo` that fall inside `poly`. */
export function lassoHits(geo: MapGeoResponse, poly: LngLat[]): string[] {
  const { name, x, y } = geo.locations
  const hits: string[] = []
  for (let i = 0; i < name.length; i++) {
    if (pointInPolygon([x[i], y[i]], poly)) hits.push(name[i])
  }
  return hits
}

/** The south-west and north-east corners spanning every location, null when there are none. */
export function bounds(geo: MapGeoResponse): [LngLat, LngLat] | null {
  const { x, y } = geo.locations
  if (x.length === 0) return null
  let minX = x[0]
  let maxX = x[0]
  let minY = y[0]
  let maxY = y[0]
  for (let i = 1; i < x.length; i++) {
    if (x[i] < minX) minX = x[i]
    if (x[i] > maxX) maxX = x[i]
    if (y[i] < minY) minY = y[i]
    if (y[i] > maxY) maxY = y[i]
  }
  return [
    [minX, minY],
    [maxX, maxY],
  ]
}
