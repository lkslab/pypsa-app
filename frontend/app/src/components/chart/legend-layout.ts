/**
 * Lays the house legend out below the chart. A figure's option places its
 * legend at `bottom: 0` and reserves no room for it: the rows a plain (never
 * paged) legend wraps into depend on the card's width, which only the client
 * knows. `layoutBottomLegends` estimates those rows from the display names,
 * pushes every box with a numeric `bottom` (grids, dataZoom sliders, the
 * geo, a graph or map series) up by the legend's height and returns that height so
 * the caller grows the chart slot by it, keeping the plot area the size the
 * template asked for. Plain module, no DOM, so the headless gallery renderer
 * uses it too; text is measured by a per-character estimate on purpose,
 * erring high, since an overestimate costs a little blank space and an
 * underestimate draws the legend over the axis.
 */

/** The chat column's usable width, what a card gets in a session. */
export const DEFAULT_FIGURE_WIDTH = 720

// ECharts' legend defaults where the option is silent.
const FONT_SIZE = 12
const ITEM_WIDTH = 25
const ITEM_HEIGHT = 14
const ITEM_GAP = 10
const PADDING = 5
/** ECharts' fixed gap between a swatch and its label. */
const ICON_TEXT_GAP = 5
/** Width of one character in em, a sans face's mixed-case average, erring high. */
const CHAR_EM = 0.62

export interface LegendBox {
  top?: unknown
  bottom?: unknown
  type?: string
  data?: unknown
  itemWidth?: unknown
  itemHeight?: unknown
  itemGap?: unknown
  padding?: unknown
  textStyle?: { fontSize?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

interface Boxed {
  bottom?: unknown
  [key: string]: unknown
}

interface BoxedSeries extends Boxed {
  type?: string
  name?: string
}

function asList<T>(value: unknown): T[] {
  if (value === undefined || value === null) return []
  return (Array.isArray(value) ? value : [value]) as T[]
}

function num(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) ? value : fallback
}

/** A legend the layout owns: one that names no `top` (the house `bottom: 0`, or nothing at all). */
export function isBottomLegend(legend: LegendBox): boolean {
  return legend.top === undefined || legend.top === null
}

/** ECharts defaults a dataZoom entry with no `type` to a slider (see
 *  `installCommon.js`'s own default), so a type-less entry is banded and lifted like one. */
export function isSlider(entry: { type?: unknown }): boolean {
  return entry.type === "slider" || entry.type === undefined
}

/** The names a legend shows: its own `data`, else every named series. */
export function legendNames(legend: LegendBox, series: BoxedSeries[]): string[] {
  const own = asList<string | { name?: string }>(legend.data)
  if (own.length > 0) {
    return own.map((entry) => (typeof entry === "string" ? entry : (entry.name ?? ""))).filter(Boolean)
  }
  const seen = new Set<string>()
  for (const entry of series) if (entry.name) seen.add(entry.name)
  return [...seen]
}

/** The rows a plain, horizontal legend wraps its labels into at `width`. */
export function legendRows(labels: string[], width: number, legend: LegendBox = {}): number {
  if (labels.length === 0) return 0
  const fontSize = num(legend.textStyle?.fontSize, FONT_SIZE)
  const itemWidth = num(legend.itemWidth, ITEM_WIDTH)
  const gap = num(legend.itemGap, ITEM_GAP)
  const padding = num(legend.padding, PADDING)
  const usable = Math.max(1, width - 2 * padding)
  let rows = 1
  let used = 0
  for (const label of labels) {
    const item = itemWidth + ICON_TEXT_GAP + Math.ceil(label.length * CHAR_EM * fontSize)
    const next = used === 0 ? item : used + gap + item
    if (used > 0 && next > usable) {
      rows += 1
      used = item
    } else {
      used = next
    }
  }
  return rows
}

/** The height in px a plain legend of `rows` rows takes, padding included. */
export function legendHeight(rows: number, legend: LegendBox = {}): number {
  if (rows === 0) return 0
  const fontSize = num(legend.textStyle?.fontSize, FONT_SIZE)
  const line = Math.max(num(legend.itemHeight, ITEM_HEIGHT), fontSize)
  const gap = num(legend.itemGap, ITEM_GAP)
  const padding = num(legend.padding, PADDING)
  return rows * line + (rows - 1) * gap + 2 * padding
}

/**
 * Places every bottom legend of `option`, makes it plain, and pushes the
 * boxes above it up by the rows it needs at `width`. Returns the px the
 * chart must grow by; `labelFor` gives the display name a legend entry shows.
 */
export function layoutBottomLegends(
  option: Record<string, unknown>,
  labelFor: (name: string) => string,
  width: number,
): number {
  const series = asList<BoxedSeries>(option.series)
  let extra = 0
  for (const legend of asList<LegendBox>(option.legend)) {
    if (!isBottomLegend(legend)) continue
    if (legend.type === undefined) legend.type = "plain"
    const labels = legendNames(legend, series).map(labelFor)
    const rows = legend.type === "plain" ? legendRows(labels, width, legend) : Math.min(1, labels.length)
    const height = legendHeight(rows, legend)
    legend.bottom = num(legend.bottom, 0) + extra
    extra += height
  }
  if (extra === 0) return 0

  const lift = (box: Boxed) => {
    if (typeof box.bottom === "number") box.bottom += extra
  }
  for (const grid of asList<Boxed>(option.grid)) lift(grid)
  for (const geo of asList<Boxed>(option.geo)) lift(geo)
  // a map's credit line and size key sit in the map's corners, so they move with the map
  for (const item of asList<Boxed & { role?: string }>(option.graphic)) {
    if (item.role === "credit" || item.role === "sizeKey") lift(item)
  }
  for (const zoom of asList<Boxed & { type?: string }>(option.dataZoom)) {
    if (isSlider(zoom)) lift(zoom)
  }
  for (const entry of series) {
    // a map series frames its own box exactly like a geo, so it moves with it
    if (entry.type === "graph" || entry.type === "treemap" || entry.type === "sankey" || entry.type === "map") lift(entry)
  }
  return extra
}
