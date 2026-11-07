/** The glyph ladder: area-true radii, sqrt-scaled widths, and the 1-2-5 reference values a legend draws. */

export const MAX_RADIUS_PX = 36
export const MAX_WIDTH_PX = 8
export const MAX_ARROW_PX = 24

/** Area-true radius in pixels: 0 when either total is 0, otherwise scales with sqrt(total). */
export function radiusFor(total: number, maxTotal: number, maxRadiusPx: number): number {
  if (total === 0 || maxTotal === 0) return 0
  return maxRadiusPx * Math.sqrt(total / maxTotal)
}

/** The largest total whose `visible` flag is set, falling back to the largest overall when none is. */
export function maxVisibleTotal(totals: number[], visible: boolean[]): number {
  const inView = totals.filter((_, i) => visible[i])
  const pool = inView.length > 0 ? inView : totals
  return pool.reduce((max, t) => Math.max(max, t), 0)
}

/** Branch line width in pixels: sqrt-scaled, min 1px, exactly 1px when value is null. */
export function branchWidth(value: number | null, maxValue: number, maxWidthPx: number): number {
  if (value === null || maxValue <= 0) return 1
  return Math.max(1, maxWidthPx * Math.sqrt(value / maxValue))
}

/** The largest 1-2-5 ladder value less than or equal to v, across decades. */
function ladderFloor(v: number): number {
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

/** Reference values for a legend: two total circles (the ladder floor of the max and of its quarter) and one branch line. */
export function legendReferences(
  maxTotal: number,
  maxRadiusPx: number,
  maxBranch: number,
  maxWidthPx: number,
): LegendReferences {
  const full = ladderFloor(maxTotal)
  const quarter = ladderFloor(maxTotal / 4)
  const values = maxTotal <= 0 ? [] : full === quarter ? [full] : [full, quarter]
  const circles = values.map((value) => ({
    value,
    radiusPx: radiusFor(value, maxTotal, maxRadiusPx),
  }))

  let line: { value: number; widthPx: number } | null = null
  if (maxBranch !== 0) {
    const value = ladderFloor(maxBranch)
    line = { value, widthPx: branchWidth(value, maxBranch, maxWidthPx) }
  }

  return { circles, line }
}
