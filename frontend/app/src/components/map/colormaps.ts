/**
 * Sequential colour scales: a value domain taken from the data, linearly
 * interpolated over a matplotlib colormap's anchor stops. Pure; consumers
 * read `rgb()` and `gradient` without touching the stop tables.
 */

import type { Rgb } from "./scene"

export type Colormap = "viridis" | "plasma" | "inferno" | "magma"

export const COLORMAPS: readonly Colormap[] = ["viridis", "plasma", "inferno", "magma"]

/**
 * 16 anchor stops per colormap, sampled evenly from matplotlib's canonical
 * 256-entry tables (`matplotlib.colormaps[name](round(linspace(0, 255, 16)))`).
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
  inferno: [
    [0, 0, 4],
    [12, 8, 38],
    [36, 12, 79],
    [66, 10, 104],
    [93, 18, 110],
    [120, 28, 109],
    [147, 38, 103],
    [174, 48, 92],
    [199, 62, 76],
    [221, 81, 58],
    [237, 105, 37],
    [248, 133, 15],
    [252, 165, 10],
    [250, 198, 45],
    [242, 230, 97],
    [252, 255, 164],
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
}

/** `raw` as a `Colormap`, null for anything unknown. */
export function parseColormap(raw: string): Colormap | null {
  return (COLORMAPS as readonly string[]).includes(raw) ? (raw as Colormap) : null
}

export interface ColorScale {
  min: number
  max: number
  /** Clamps `value` into `[min, max]` and interpolates the colormap at that point. */
  rgb(value: number): Rgb
  /** CSS `linear-gradient(to right, ...)` over the colormap's stops, for colorbars and swatches. */
  gradient: string
}

/** Linear interpolation between the two stops `t` (in `[0, 1]`) falls between. */
function interpolate(stops: readonly Rgb[], t: number): Rgb {
  const scaled = t * (stops.length - 1)
  const i0 = Math.floor(scaled)
  const i1 = Math.min(i0 + 1, stops.length - 1)
  const frac = scaled - i0
  const a = stops[i0]!
  const b = stops[i1]!
  return [
    Math.round(a[0] + (b[0] - a[0]) * frac),
    Math.round(a[1] + (b[1] - a[1]) * frac),
    Math.round(a[2] + (b[2] - a[2]) * frac),
  ]
}

/** Evenly spaced percentage stops spanning the colormap's own table, min colour to max colour. */
function buildGradient(stops: readonly Rgb[]): string {
  const parts = stops.map((rgb, i) => {
    const pct = (i / (stops.length - 1)) * 100
    return `rgb(${rgb[0]}, ${rgb[1]}, ${rgb[2]}) ${pct}%`
  })
  return `linear-gradient(to right, ${parts.join(", ")})`
}

/**
 * A colour scale over `values`' non-null finite entries, `null` when there
 * is none so a host can tell no data from all zeros. `min`/`max` come from
 * the data, never a fixed range, so negative domains render correctly. A
 * degenerate domain (`min === max`) maps every value to the colormap's
 * middle stop.
 */
export function colorScale(values: (number | null)[], cmap: Colormap): ColorScale | null {
  let min = Number.POSITIVE_INFINITY
  let max = Number.NEGATIVE_INFINITY
  for (const value of values) {
    if (value === null || !Number.isFinite(value)) continue
    if (value < min) min = value
    if (value > max) max = value
  }
  if (!Number.isFinite(min)) return null

  const stops = STOPS[cmap]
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

/** 16 stops of ColorBrewer's RdBu (red low, blue high), a diverging table kept out of `COLORMAPS`. */
const RDBU: readonly Rgb[] = [
  [103, 0, 31],
  [153, 16, 39],
  [190, 48, 54],
  [214, 96, 77],
  [234, 142, 112],
  [247, 183, 153],
  [253, 219, 199],
  [249, 238, 231],
  [234, 241, 245],
  [209, 229, 240],
  [167, 208, 228],
  [120, 180, 213],
  [67, 147, 195],
  [44, 117, 180],
  [24, 84, 147],
  [5, 48, 97],
]

/** `n` CSS colours sampled evenly end to end along `name`'s stops. */
export function colorRamp(name: Colormap | "rdbu", n: number): string[] {
  const stops = name === "rdbu" ? RDBU : STOPS[name]
  return Array.from({ length: n }, (_, i) => {
    const [r, g, b] = interpolate(stops, n === 1 ? 0.5 : i / (n - 1))
    return `rgb(${r}, ${g}, ${b})`
  })
}
