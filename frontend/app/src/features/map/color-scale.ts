/**
 * Sequential color scales for the by-value map channels, a value domain
 * taken from the loaded data, linearly interpolated over a matplotlib
 * colormap's anchor stops. Pure, no rendering - MapView and the legend
 * consume `rgb()` and `gradient` without touching the stop tables directly.
 */

export type Colormap = "viridis" | "magma" | "plasma" | "cividis"

export const COLORMAPS: readonly Colormap[] = ["viridis", "magma", "plasma", "cividis"]

type Rgb = [number, number, number]

/** Neutral gray for members with no value at all (not part of any colormap). */
export const NULL_RGB: Rgb = [128, 128, 128]

/**
 * 16 anchor stops per colormap, sampled evenly from matplotlib's canonical
 * (256-entry) tables. Enough to interpolate a visually faithful gradient
 * without shipping the full arrays or a d3 dependency.
 */
const STOPS: Record<Colormap, readonly Rgb[]> = {
  viridis: [
    [68, 1, 84],
    [72, 26, 108],
    [71, 47, 125],
    [65, 68, 135],
    [57, 86, 140],
    [49, 104, 142],
    [42, 120, 142],
    [35, 136, 142],
    [31, 152, 139],
    [34, 168, 132],
    [53, 183, 121],
    [84, 197, 104],
    [122, 209, 81],
    [165, 219, 54],
    [210, 226, 27],
    [253, 231, 37],
  ],
  magma: [
    [0, 0, 4],
    [11, 9, 36],
    [32, 17, 75],
    [59, 15, 112],
    [87, 21, 126],
    [114, 31, 129],
    [140, 41, 129],
    [168, 50, 125],
    [196, 60, 117],
    [222, 73, 104],
    [241, 96, 93],
    [250, 127, 94],
    [254, 159, 109],
    [254, 191, 132],
    [253, 222, 160],
    [252, 253, 191],
  ],
  plasma: [
    [13, 8, 135],
    [51, 5, 151],
    [80, 2, 162],
    [106, 0, 168],
    [132, 5, 167],
    [156, 23, 158],
    [177, 42, 144],
    [195, 61, 128],
    [211, 81, 113],
    [225, 100, 98],
    [237, 121, 83],
    [246, 143, 68],
    [252, 166, 54],
    [254, 192, 41],
    [249, 220, 36],
    [240, 249, 33],
  ],
  cividis: [
    [0, 34, 78],
    [0, 46, 108],
    [30, 58, 111],
    [53, 69, 108],
    [71, 81, 108],
    [87, 93, 109],
    [102, 105, 112],
    [117, 117, 117],
    [132, 130, 121],
    [148, 142, 119],
    [165, 156, 116],
    [183, 169, 110],
    [200, 184, 102],
    [219, 199, 90],
    [238, 214, 73],
    [254, 232, 56],
  ],
}

/** `field` as a `Colormap`, falling back to `"viridis"` for `""` or anything unknown. */
export function parseColormap(field: string): Colormap {
  return (COLORMAPS as readonly string[]).includes(field) ? (field as Colormap) : "viridis"
}

export interface ColorScale {
  min: number
  max: number
  /** Clamps `value` into `[min, max]` and interpolates the colormap at that point. */
  rgb(value: number): Rgb
  /** CSS `linear-gradient(to right, ...)` over the colormap's stops, for colorbars and select swatches. */
  gradient: string
}

/** Linear interpolation between the two stops `t` (in `[0, 1]`) falls between. */
function interpolate(stops: readonly Rgb[], t: number): Rgb {
  const scaled = t * (stops.length - 1)
  const i0 = Math.floor(scaled)
  const i1 = Math.min(i0 + 1, stops.length - 1)
  const frac = scaled - i0
  const a = stops[i0]
  const b = stops[i1]
  return [
    Math.round(a[0] + (b[0] - a[0]) * frac),
    Math.round(a[1] + (b[1] - a[1]) * frac),
    Math.round(a[2] + (b[2] - a[2]) * frac),
  ]
}

/** Evenly spaced percentage stops spanning the colormap's own table, min-color to max-color. */
function buildGradient(stops: readonly Rgb[]): string {
  const parts = stops.map((rgb, i) => {
    const pct = (i / (stops.length - 1)) * 100
    return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]}) ${pct}%`
  })
  return `linear-gradient(to right, ${parts.join(", ")})`
}

/**
 * A color scale over `values`' non-null finite entries, or null when none
 * are finite. `min`/`max` come from the data, never a fixed range, so
 * negative domains render correctly. A degenerate domain (`min === max`)
 * maps every value to the colormap's middle stop.
 */
export function colorScale(values: (number | null)[], colormap: Colormap): ColorScale | null {
  let min = Number.POSITIVE_INFINITY
  let max = Number.NEGATIVE_INFINITY
  for (const value of values) {
    if (value === null || !Number.isFinite(value)) continue
    if (value < min) min = value
    if (value > max) max = value
  }
  if (!Number.isFinite(min)) return null

  const stops = STOPS[colormap]
  const span = max - min
  return {
    min,
    max,
    gradient: buildGradient(stops),
    rgb(value: number): Rgb {
      const t = span === 0 ? 0.5 : (Math.min(max, Math.max(min, value)) - min) / span
      return interpolate(stops, t)
    },
  }
}
