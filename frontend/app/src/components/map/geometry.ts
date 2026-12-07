/** Plane geometry in the lng/lat plane: lasso membership and the bounds of a point set. */

import type { Bounds, LngLat } from "./scene"

/** Whether `p` lies inside `poly`, by ray casting (even-odd rule). */
function pointInPolygon(p: LngLat, poly: readonly LngLat[]): boolean {
  const [px, py] = p
  let inside = false
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i]!
    const [xj, yj] = poly[j]!
    const crosses = yi > py !== yj > py && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi
    if (crosses) inside = !inside
  }
  return inside
}

/** Ids of the points that fall inside `polygon`, in input order. */
export function lassoHits(
  points: readonly { id: string; position: LngLat }[],
  polygon: readonly LngLat[],
): string[] {
  const hits: string[] = []
  for (const point of points) {
    if (pointInPolygon(point.position, polygon)) hits.push(point.id)
  }
  return hits
}

/** The box spanning every position, null when there are none. */
export function boundsOf(positions: readonly LngLat[]): Bounds | null {
  const first = positions[0]
  if (!first) return null
  let [west, south] = first
  let [east, north] = first
  for (const [x, y] of positions) {
    if (x < west) west = x
    if (x > east) east = x
    if (y < south) south = y
    if (y > north) north = y
  }
  return { west, south, east, north }
}

/** The box spanning every box, null when there are none. */
export function unionBounds(bounds: readonly Bounds[]): Bounds | null {
  const first = bounds[0]
  if (!first) return null
  const union = { ...first }
  for (const b of bounds) {
    union.west = Math.min(union.west, b.west)
    union.south = Math.min(union.south, b.south)
    union.east = Math.max(union.east, b.east)
    union.north = Math.max(union.north, b.north)
  }
  return union
}
