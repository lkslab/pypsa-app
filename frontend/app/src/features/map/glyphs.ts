/**
 * Pure geometry for map glyphs: pie wedges over buses, tapered lines over branches,
 * and the legend's reference values. Works in pixel radii and lng/lat centers,
 * converting between the two through degrees-per-pixel at a given zoom and latitude.
 */

import type { LngLat } from "./geometry"

export const MAX_RADIUS_PX = 36
export const MAX_WIDTH_PX = 8
export const MAX_ARROW_PX = 24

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

/**
 * Each half-glyph's wedge angles for a split circle. Both halves start at
 * 3 o'clock (`-pi/2`): "upper" runs to `+pi/2` (9 o'clock) increasing, in
 * input order; "lower" mirrors it from `-pi/2` down to `-3pi/2` decreasing,
 * so `wedgePolygon` receives `start > end` and samples the arc clockwise
 * (east, then south, then west).
 */
export function halfWedgeAngles(wedges: Wedge[], half: "upper" | "lower"): WedgeAngle[] {
  const total = wedges.reduce((sum, w) => sum + w.value, 0)
  let angle = -Math.PI / 2
  return wedges.map((w) => {
    const span = total > 0 ? (w.value / total) * Math.PI : 0
    const start = angle
    const end = half === "upper" ? start + span : start - span
    angle = end
    return { ...w, start, end }
  })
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

/** A flow arrow's head size in pixels: sqrt-scaled by |value|, 0 for null, 0 or a non-positive max. */
export function arrowHead(value: number | null, maxValue: number, maxArrowPx: number): number {
  if (value === null || value === 0 || maxValue <= 0) return 0
  return maxArrowPx * Math.sqrt(Math.abs(value) / maxValue)
}

/**
 * An isosceles triangle centred on the `from`-`to` midpoint, tip toward `to`,
 * `headPx` tall and wide. Works in pixel space: direction and the
 * perpendicular are computed from the two points converted through `dpp`,
 * then the tip and base corners are converted back. Empty for a zero head or
 * coincident points.
 */
export function arrowPolygon(from: LngLat, to: LngLat, headPx: number, dpp: { x: number; y: number }): LngLat[] {
  if (headPx === 0) return []
  const [x0, y0] = from
  const [x1, y1] = to
  const dxPx = (x1 - x0) / dpp.x
  const dyPx = (y1 - y0) / dpp.y
  const len = Math.hypot(dxPx, dyPx)
  if (len === 0) return []
  const dirX = dxPx / len
  const dirY = dyPx / len
  const perpX = -dirY
  const perpY = dirX
  const mPxX = dxPx / 2
  const mPxY = dyPx / 2
  const half = headPx / 2
  const toLngLat = (px: number, py: number): LngLat => [x0 + px * dpp.x, y0 + py * dpp.y]
  const tip = toLngLat(mPxX + dirX * half, mPxY + dirY * half)
  const base1 = toLngLat(mPxX - dirX * half + perpX * half, mPxY - dirY * half + perpY * half)
  const base2 = toLngLat(mPxX - dirX * half - perpX * half, mPxY - dirY * half - perpY * half)
  return [tip, base1, base2]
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
