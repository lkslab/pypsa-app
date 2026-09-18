/**
 * Pure geometry for map glyphs: pie wedges over buses, tapered lines over branches,
 * and the legend's reference values. Works in pixel radii and lng/lat centers,
 * converting between the two through degrees-per-pixel at a given zoom and latitude.
 */

import type { LngLat } from "./geometry"

export const MAX_RADIUS_PX = 36
export const MAX_WIDTH_PX = 8

/** Degrees of longitude and latitude per screen pixel, web mercator, 512px tiles. */
export function degPerPx(zoom: number, latitude: number): { x: number; y: number } {
  const x = 360 / (512 * 2 ** zoom)
  const y = x * Math.cos((latitude * Math.PI) / 180)
  return { x, y }
}

export interface Wedge {
  carrier: string
  value: number
}

export interface WedgeAngle extends Wedge {
  start: number
  end: number
}

/** Each wedge's start and end angle, radians from 12 o'clock, counterclockwise, in input order. */
export function wedgeAngles(wedges: Wedge[]): WedgeAngle[] {
  const total = wedges.reduce((sum, w) => sum + w.value, 0)
  let angle = 0
  return wedges.map((w) => {
    const span = total > 0 ? (w.value / total) * 2 * Math.PI : 0
    const start = angle
    const end = start + span
    angle = end
    return { ...w, start, end }
  })
}

/**
 * A closed lng/lat polygon for one wedge: center, the arc from `start` to `end`
 * sampled at `ceil(5 * |span|) + 1` points (PyPSA's points_per_radian = 5), then
 * back to center.
 */
export function wedgePolygon(
  center: LngLat,
  radiusPx: number,
  start: number,
  end: number,
  dpp: { x: number; y: number },
): LngLat[] {
  const [cx, cy] = center
  const span = end - start
  const pointCount = Math.ceil(5 * Math.abs(span)) + 1
  const arc: LngLat[] = []
  for (let i = 0; i < pointCount; i++) {
    const t = pointCount === 1 ? start : start + (span * i) / (pointCount - 1)
    arc.push([cx - radiusPx * Math.sin(t) * dpp.x, cy + radiusPx * Math.cos(t) * dpp.y])
  }
  return [center, ...arc, center]
}

/** Area-true radius in pixels: 0 when either total is 0, otherwise scales with sqrt(total). */
export function radiusFor(total: number, maxTotal: number, maxRadiusPx: number): number {
  if (total === 0 || maxTotal === 0) return 0
  return maxRadiusPx * Math.sqrt(total / maxTotal)
}

/** The largest total among glyphs inside bounds, falling back to the global max. */
export function maxVisibleTotal(
  glyphs: { x: number; y: number; total: number }[],
  bounds: [[number, number], [number, number]] | null,
): number {
  const visible = bounds
    ? glyphs.filter((g) => {
        const [[minLng, minLat], [maxLng, maxLat]] = bounds
        return g.x >= minLng && g.x <= maxLng && g.y >= minLat && g.y <= maxLat
      })
    : []
  const pool = visible.length > 0 ? visible : glyphs
  return pool.reduce((max, g) => Math.max(max, g.total), 0)
}

/** Branch line width in pixels: sqrt-scaled, min 1px, exactly 1px when value is null. */
export function branchWidth(value: number | null, maxValue: number, maxWidthPx: number): number {
  if (value === null || maxValue <= 0) return 1
  return Math.max(1, maxWidthPx * Math.sqrt(value / maxValue))
}

/** The largest 1-2-5 ladder value less than or equal to v, across decades. */
export function ladderFloor(v: number): number {
  if (v <= 0) return 0
  const exp = Math.floor(Math.log10(v))
  for (let e = exp + 1; e >= exp - 1; e--) {
    for (const base of [5, 2, 1]) {
      const candidate = base * 10 ** e
      if (candidate <= v) return candidate
    }
  }
  return 0
}

export interface LegendReferences {
  circles: { value: number; radiusPx: number }[]
  line: { value: number; widthPx: number } | null
}

/** Reference values for the legend: two bus-total circles and one branch-value line. */
export function legendReferences(
  maxBusTotal: number,
  maxBranchValue: number,
  maxRadiusPx: number,
  maxWidthPx: number,
): LegendReferences {
  const full = ladderFloor(maxBusTotal)
  const quarter = ladderFloor(maxBusTotal / 4)
  const values = maxBusTotal <= 0 ? [] : full === quarter ? [full] : [full, quarter]
  const circles = values.map((value) => ({ value, radiusPx: radiusFor(value, maxBusTotal, maxRadiusPx) }))

  let line: { value: number; widthPx: number } | null = null
  if (maxBranchValue !== 0) {
    const value = ladderFloor(maxBranchValue)
    line = { value, widthPx: branchWidth(value, maxBranchValue, maxWidthPx) }
  }

  return { circles, line }
}
