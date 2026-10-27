/**
 * Binds a stored chart spec into a concrete ECharts option: dataset rows, carrier
 * colours and display names, with the raw ids kept in the option. No React or DOM,
 * so the headless gallery renderer imports it.
 */
import type { ECharts, EChartsOption } from "echarts"
import { inkOn, shade, withAlpha } from "@/lib/registry/colour"
import { axisScale, displayUnit, formatCompact, formatQuantity, formatTickWords, formatWords, isScalable } from "./format"
import { hoverStateFor, SERIES_ROW } from "./hover-row"
import { AMOUNT_SIZE, applyHouseStyle, CREDIT_SIZE, FONT_SIZE, SANKEY_NODE_WIDTH, textWidth } from "./house-style"
import { DEFAULT_FIGURE_WIDTH, isBottomLegend, layoutBottomLegends, legendNames, type LegendBox } from "./legend-layout"

export interface FigureSpec {
  version?: 1
  option: Record<string, unknown>
  /** Data kept beside the option, by dataset id. A stored chart inlines its data and carries none. */
  datasets?: Record<string, { columns: string[]; rows: unknown[][] }>
  /** The chart slot height in px the figure asks the card for. */
  height?: number
  /** GeoJSON FeatureCollections the option's geo component and map series name. */
  maps?: Record<string, unknown>
  /** Which frame columns sit on x and the series split: names the dimension of category axis labels. */
  encoding?: { x?: string | null; series?: string | null; time?: boolean } | null
  /** The unit of the values drawn, as the spec names it; a sankey letters its nodes and return arcs with it. */
  unit?: string | null
}

/** The colours of a resource map's context layers, keyed by the `mapRole` the compiler tags each series with. */
export interface MapTokens {
  land: string
  water: string
  forest: string
  builtUp: string
  river: string
  motorway: string
  trunk: string
  rail: string
  coast: string
  stateBorder: string
  countryBorder: string
  place: string
  /** Land open to a technology, Natura 2000 hatching and excluded weather cells (`land_availability`). */
  open?: string
  natura?: string
  excluded?: string
  /** The grid's 380 kV and 220 kV circuits and its DC links. */
  ac380?: string
  ac220?: string
  dc?: string
  /** A network map's lines and the links that join its sites. */
  gridLine?: string
  gridLink?: string
  /** CORINE's urban fabric and its industry, commerce and transport land (`built_up`). */
  urban?: string
  industrial?: string
}

/** The theme's chrome and ramps, one block of `chart-tokens.json`. */
export interface ChartTheme {
  categorical: string[]
  sequential: string[]
  diverging: string[]
  ink: string
  muted: string
  grid: string
  axis: string
  /** A map's land fill and its hairline border; the sea is the page ground. */
  land: string
  landBorder: string
  /** A resource map's context by role (`mapRole`): the window's land, water, forest, built-up land, rivers,
   * roads, rail, borders and town marks. Absent on an older theme: the context keeps ECharts' own colours. */
  map?: MapTokens
  /** The five-step ramps a weather-cell raster's bands take, by technology (`colorKey.value` of `ramp:<name>`). */
  ramps?: Record<string, string[]>
  /** The card ground a treemap's level bands and gaps take, so they sit on the page instead of glaring white. */
  surface: string
  /** The icon style's support greys: ticks and map outlines, the ground strip, grid lines and period bands. */
  steel: string
  steelLight: string
  pale: string
  /** The six fixed accents for series that are not carriers, in order, never cycled past six. */
  accents: string[]
  /** One hue per sector of the chart vocabulary (`sectors.py`), `Other` the light steel. */
  sectors: Record<string, string>
}

export interface FigureStyle {
  /** A colour for a raw id, `dimension` being the colorKey's (absent for a bare name). */
  colorFor: (name: string, dimension?: string) => string | undefined
  /** The display name for a raw id; the id itself when nothing names it better. */
  nameFor: (name: string, dimension?: string) => string
  /**
   * The name before the naming convention rewrote it, for two ids it letters
   * alike in one chart (`low voltage` and `electricity distribution grid`
   * both "Distribution grid"). Absent: `nameFor` is used as it is.
   */
  plainNameFor?: (name: string, dimension?: string) => string
  /** Chrome colours and ramps. Absent: the option keeps ECharts' own. */
  theme?: ChartTheme
}

export interface FigureLayout {
  /** The chart's width in px, what the legend rows are counted against. */
  width?: number
  /** One of the option's `colorings` to draw in; absent, the option's own `coloring`. */
  coloring?: string
}

export interface BoundFigure {
  option: EChartsOption
  /** The slot height: the figure's own plus the rows its bottom legend needs. */
  height: number
  /** The px of that height the bottom legend takes at the bound width. */
  legendHeight: number
  /** Maps to register before `setOption`, keyed by the content-hashed names the option now uses. */
  maps: Record<string, unknown>
}

export const DEFAULT_FIGURE_HEIGHT = 360

interface DatasetEntry {
  id?: string
  source?: unknown
  [key: string]: unknown
}

interface ColorKey {
  dimension: string
  value: string
}

interface TitleEntry {
  text?: unknown
  /** A facet panel's title names a member of this dimension; the text is its display name. */
  labelKey?: ColorKey
  [key: string]: unknown
}

interface StyledItem {
  name?: string
  colorKey?: ColorKey
  /** What the item is named by when its colorKey is not its carrier (a sankey node coloured by sector). */
  nameKey?: ColorKey
  /** Its colorKey under each of the option's `colorings`. */
  colorKeys?: Record<string, ColorKey>
  itemStyle?: { color?: unknown; [key: string]: unknown }
  /** A treemap sector's carriers. */
  children?: unknown
  label?: { color?: unknown; [key: string]: unknown }
  upperLabel?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

interface SeriesEntry extends StyledItem {
  type?: string
  /** A `custom` series' drawing on a resource map (`cells`, `image`) and the cell it draws. */
  customKind?: string
  cellSize?: number
  cellBorder?: number
  /** The window the cells stop at: west, north, east, south. */
  cellWindow?: number[]
  color?: unknown
  colorBy?: string
  lineStyle?: { color?: unknown; [key: string]: unknown }
  areaStyle?: { color?: unknown; [key: string]: unknown }
  label?: { formatter?: unknown; show?: unknown; [key: string]: unknown }
  upperLabel?: { formatter?: unknown; [key: string]: unknown }
  data?: unknown
  stack?: unknown
  links?: unknown
  /** A sankey's cut loop edges, drawn as return arcs by the client (`sankey-returns.ts`). */
  returns?: unknown
  /** A conversion graph's sector ellipses, drawn by the client (`graph-sectors.ts`). */
  sectors?: unknown
  /** Set on a dense graph whose component labels wait for the zoomed-in view. */
  detailLabels?: boolean
  map?: string
  /** A resource map's context series: themed by role, never by the palette. */
  mapRole?: string
  datasetId?: unknown
  colorKey?: ColorKey
  encode?: unknown
  xAxisIndex?: unknown
  yAxisIndex?: unknown
}

/** A graph edge; the conversion graph names the bus carrier each one touches. */
interface GraphLink {
  carrier?: unknown
  colorKey?: ColorKey
  lineStyle?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

interface AxisEntry {
  type?: string
  name?: string
  min?: unknown
  max?: unknown
  axisLabel?: { formatter?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

/** `option.dataset`/`option.series`/axes accept either one entry or an array of them. */
function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value ? [value as T] : []
}

function hasOwnColor(series: SeriesEntry): boolean {
  return (
    series.color !== undefined ||
    series.itemStyle?.color !== undefined ||
    series.lineStyle?.color !== undefined ||
    series.areaStyle?.color !== undefined
  )
}

/**
 * Colours every series in `seriesValue` (a single entry or an array, as
 * ECharts' own `option.series` accepts) whose `name` resolves through
 * `colorFor` and carries no colour of its own. Mutates each series entry in
 * place. Shared by `bindFigure` below and
 * `bindPlotOption` (`@/features/reports/bind-option`), so an assistant
 * figure and a report chart colour their series by exactly the same rule.
 */
export function colorSeriesByName(
  seriesValue: unknown,
  colorFor: (name: string) => string | undefined,
): void {
  for (const series of asList<SeriesEntry>(seriesValue)) {
    if (!series.name || hasOwnColor(series)) continue
    const color = colorFor(series.name as string)
    if (!color) continue
    series.itemStyle = { ...series.itemStyle, color }
  }
}

/**
 * Colours each named data item (pie slices, sankey nodes, per-carrier bars,
 * treemap leaves) that has none of its own. A treemap sector's `children`
 * are visited even when the sector header carries a colour of its own.
 */
const LABEL_DARK = "#0b0b0b"
const LABEL_LIGHT = "#ffffff"

function colourItems(items: unknown, colorFor: FigureStyle["colorFor"], inkOnFill = false) {
  for (const item of asList<StyledItem>(items)) {
    if (!item || typeof item !== "object") continue
    if (item.children !== undefined) colourItems(item.children, colorFor, inkOnFill)
    if (!item.name || item.itemStyle?.color !== undefined) continue
    const color = item.colorKey ? colorFor(item.colorKey.value, item.colorKey.dimension) : colorFor(item.name)
    if (!color) continue
    item.itemStyle = { ...item.itemStyle, color }
    // Leaf labels sit on their fill and take the ink that reads on it; a group header
    // is drawn on the page ground, so it keeps the theme ink (`applyTheme`).
    const ink = inkOnFill && item.children === undefined ? inkOn(color, LABEL_DARK, LABEL_LIGHT) : null
    if (ink && item.label?.color === undefined) item.label = { ...item.label, color: ink }
  }
}

/** From this magnitude an axis without a scalable unit letters its ticks in word steps (20k). */
const WORD_TICKS = 1e4

/** A readable tick for any magnitude: exponent form where decimals would print noise or run long. */
export function formatTick(value: number): string {
  if (value === 0) return "0"
  const abs = Math.abs(value)
  if (abs < 1e-4 || abs >= 1e6) return value.toExponential(1).replace(/\.0e/, "e").replace("e+", "e")
  return value.toLocaleString("en-US", { maximumFractionDigits: 4 })
}

const axisIndex = (v: unknown) => (typeof v === "number" ? v : 0)
const isValueAxis = (a: AxisEntry | undefined) => a !== undefined && (a.type === "value" || a.type === "log")

/** The number a cartesian data item carries: the item, its `value`, or the last entry of a pair. */
function itemNumber(item: unknown): number | undefined {
  const raw = item && typeof item === "object" && !Array.isArray(item) ? (item as { value?: unknown }).value : item
  const v = Array.isArray(raw) ? raw[raw.length - 1] : raw
  return typeof v === "number" && Number.isFinite(v) ? v : undefined
}

/**
 * The largest magnitude each value axis has to show: the series bound to it
 * (stacks summed per sign and slot) and an extent the compiler fixed on it.
 */
function axisMagnitudes(option: Record<string, unknown>, xAxes: AxisEntry[], yAxes: AxisEntry[]): Map<AxisEntry, number> {
  const out = new Map<AxisEntry, number>()
  const bump = (axis: AxisEntry, v: number) => out.set(axis, Math.max(out.get(axis) ?? 0, Math.abs(v)))
  const stacks = new Map<string, { axis: AxisEntry; up: number[]; down: number[] }>()
  for (const entry of asList<SeriesEntry>(option.series)) {
    if (entry.type !== "bar" && entry.type !== "line" && entry.type !== "scatter") continue
    const y = yAxes[axisIndex(entry.yAxisIndex)]
    const x = xAxes[axisIndex(entry.xAxisIndex)]
    const axis = isValueAxis(y) ? y : isValueAxis(x) ? x : undefined
    if (!axis) continue
    const stack = typeof entry.stack === "string" ? entry.stack : undefined
    const slot = stack ? stacks.get(`${stack}:${yAxes.indexOf(y)}:${xAxes.indexOf(x)}`) : undefined
    const sums = stack && !slot ? { axis, up: [], down: [] } : slot
    if (stack && sums && !slot) stacks.set(`${stack}:${yAxes.indexOf(y)}:${xAxes.indexOf(x)}`, sums)
    asList<unknown>(entry.data).forEach((item, i) => {
      const v = itemNumber(item)
      if (v === undefined) return
      if (!sums) {
        bump(axis, v)
        return
      }
      const side = v < 0 ? sums.down : sums.up
      side[i] = (side[i] ?? 0) + v
    })
  }
  for (const { axis, up, down } of stacks.values()) for (const v of [...up, ...down]) if (v !== undefined) bump(axis, v)
  for (const axis of [...xAxes, ...yAxes]) {
    if (!isValueAxis(axis)) continue
    for (const edge of [axis.min, axis.max]) if (typeof edge === "number") bump(axis, edge)
  }
  return out
}

/** The width of one category's slot on a vertical bar chart, and the room its value axis labels take. */
const BAR_SLOT = 76
/** The widest a few-bars slot grows for a long category name. */
const FEW_SLOT_MAX = 180
const VALUE_LABELS = 64
const CHART_SIDES = 32

/**
 * A vertical bar chart with a few categories keeps its bars together: the
 * single grid takes only `BAR_SLOT` per category (plus the value axis'
 * labels) and sits centred, instead of spreading two bars over the whole
 * width. Faceted charts (several grids) and horizontal bars are left alone.
 */
function fitFewBars(option: Record<string, unknown>, width: number, nameFor: (name: string) => string = (n) => n): void {
  const grid = option.grid
  if (!grid || typeof grid !== "object" || Array.isArray(grid)) return
  const xAxis = option.xAxis
  const yAxis = option.yAxis
  if (Array.isArray(xAxis) || Array.isArray(yAxis)) return
  const x = xAxis as AxisEntry | undefined
  const y = yAxis as AxisEntry | undefined
  if (x?.type !== "category" || !isValueAxis(y)) return
  const series = asList<SeriesEntry>(option.series)
  // a comparison's net totals ride on the bars and take no room of their own
  if (!series.length || !series.every((s) => s.type === "bar" || s.role === "total")) return
  const members = asList<unknown>((x as { data?: unknown }).data)
  const categories = members.length
  if (!categories) return
  // a slot holds its longest name on two lines (a scenario's name can be long)
  const longest = Math.max(...members.map((m) => textWidth(nameFor(String(m)), FONT_SIZE)))
  const slot = Math.min(FEW_SLOT_MAX, Math.max(BAR_SLOT, Math.ceil(longest / 2) + 16))
  const wanted = VALUE_LABELS + categories * slot
  if (wanted >= width - CHART_SIDES) return
  Object.assign(grid, { left: "center", width: wanted })
  x.axisLabel = { ...x.axisLabel, width: slot - 8 }
  delete (grid as { right?: unknown }).right
}

/**
 * A chart that says how wide its plot needs to be (`plotWidth`, px: a duration
 * curve with a few levels) takes that much, centred, when the card is wider;
 * on a narrower card it fills the card. The hint never reaches ECharts.
 */
function fitPlotWidth(option: Record<string, unknown>, width: number): void {
  const wanted = option.plotWidth
  delete option.plotWidth
  const grid = option.grid
  if (typeof wanted !== "number" || !grid || typeof grid !== "object" || Array.isArray(grid)) return
  if (wanted >= width - CHART_SIDES) return
  Object.assign(grid, { left: "center", width: wanted })
  delete (grid as { right?: unknown }).right
}

/** The room either side of a map's credit line: the map's frame and the line's inset. */
const CREDIT_SIDES = 2 * (8 + 4)

/** A map's credit line wraps onto a second line when the card is too narrow for it. */
function fitCredit(option: Record<string, unknown>, width: number): void {
  for (const item of asList<{ role?: unknown; style?: Record<string, unknown> }>(option.graphic)) {
    if (item?.role !== "credit" || typeof item.style?.text !== "string") continue
    const room = width - CREDIT_SIDES
    if (textWidth(item.style.text, CREDIT_SIZE) > room) item.style = { ...item.style, width: room, overflow: "break" }
  }
}

/** Between a sankey node and the column after it, the label's gap to that column's nodes. */
const SANKEY_LABEL_GAP = 6
/** Under this room a label keeps the compiler's width: a few letters and an ellipsis name nothing. */
const SANKEY_LABEL_MIN = 48

/**
 * The columns a sankey lays its nodes on: one more than the longest path
 * from a source through `links`, which is where ECharts puts each node
 * (sinks on the last column under `nodeAlign: "justify"`). 0 when the links
 * are not a DAG.
 */
function sankeyColumns(links: GraphLink[]): number {
  const next = new Map<string, string[]>()
  const pending = new Map<string, number>()
  for (const { source, target } of links) {
    if (typeof source !== "string" || typeof target !== "string") continue
    next.set(source, [...(next.get(source) ?? []), target])
    pending.set(target, (pending.get(target) ?? 0) + 1)
    if (!pending.has(source)) pending.set(source, 0)
  }
  const depth = new Map<string, number>()
  const order = [...pending].filter(([, waiting]) => waiting === 0).map(([name]) => name)
  for (let i = 0; i < order.length; i++) {
    const name = order[i]
    const here = depth.get(name) ?? 0
    for (const target of next.get(name) ?? []) {
      depth.set(target, Math.max(depth.get(target) ?? 0, here + 1))
      const waiting = (pending.get(target) ?? 0) - 1
      pending.set(target, waiting)
      if (waiting === 0) order.push(target)
    }
  }
  if (order.length !== pending.size) return 0
  return Math.max(0, ...depth.values()) + 1
}

/**
 * `name` on at most `lines` lines of `room` px: as many words as fit on each,
 * the last line cut with an ellipsis when the rest overflows it. A word wider
 * than the room is left whole for ECharts' own truncation.
 */
export function wrapLabel(name: string, room: number, lines = 2, size: number = FONT_SIZE): string {
  if (!Number.isFinite(room) || textWidth(name, size) <= room) return name
  const words = name.split(" ")
  const out: string[] = []
  let next = 0
  while (next < words.length && out.length < lines - 1) {
    let line = words[next++]
    while (next < words.length && textWidth(`${line} ${words[next]}`, size) <= room) line = `${line} ${words[next++]}`
    out.push(line)
  }
  if (next < words.length) {
    let rest = words.slice(next).join(" ")
    if (textWidth(rest, size) > room) {
      while (rest.length > 1 && textWidth(`${rest}…`, size) > room) rest = rest.slice(0, -1).trimEnd()
      rest = `${rest}…`
    }
    out.push(rest)
  }
  return out.join("\n")
}

/** Under this room a sankey name may take a third line: about ten letters a line leaves two too few for most names. */
const SANKEY_THREE_LINES = 96

/**
 * A sankey's labels fitted to its columns at `width`. A name wider than the
 * gap to the next column is cut with an ellipsis rather than lost: ECharts
 * drops the smaller node's label of two that overlap, and a long name runs
 * into the next column's labels. Each node's hover card is sized to its whole
 * name and amount, since the emphasis state inherits the cut width.
 */
function fitSankeyLabels(
  option: Record<string, unknown>,
  width: number,
  unit: string | undefined,
  nameFor: (raw: string) => string,
): void {
  const px = (value: unknown) => (typeof value === "number" ? value : 0)
  for (const entry of asList<SeriesEntry>(option.series)) {
    if (entry.type !== "sankey") continue
    const columns = sankeyColumns(asList<GraphLink>(entry.links))
    const label = entry.label ?? {}
    const given = typeof label.width === "number" ? label.width : Infinity
    if (columns > 1) {
      const pitch = (width - px(entry.left) - px(entry.right) - SANKEY_NODE_WIDTH) / (columns - 1)
      const room = Math.floor(pitch - SANKEY_NODE_WIDTH - SANKEY_LABEL_GAP)
      if (room < given && room >= SANKEY_LABEL_MIN) entry.label = { ...label, width: room, overflow: "truncate" }
    }
    // the hover card: the whole name on one line, the amount (a structure-only
    // sankey has none to letter), and what a merged chain took in
    const lettered = entry.amounts !== false
    const card = (p: { name?: string; value?: unknown; data?: unknown }) => {
      const via = viaText(p.data, nameFor)
      const amount = lettered && typeof p.value === "number" ? `\n{amount|${formatQuantity(p.value, unit)}}` : ""
      return `${nameFor(p.name ?? "")}${amount}${via ? `\n{amount|${via}}` : ""}`
    }
    if (typeof entry.label?.formatter === "function") {
      const emphasis = (entry.emphasis ?? {}) as { label?: object }
      entry.emphasis = { ...emphasis, label: { ...emphasis.label, formatter: card } }
    }
    for (const node of asList<StyledItem & { value?: unknown; emphasis?: { label?: object } }>(entry.data)) {
      if (!node?.name) continue
      const rows = [textWidth(nameFor(node.name), FONT_SIZE)]
      if (typeof node.value === "number") rows.push(textWidth(formatQuantity(node.value, unit), AMOUNT_SIZE))
      const via = viaText(node, nameFor)
      if (via) rows.push(textWidth(via, AMOUNT_SIZE))
      node.emphasis = { ...node.emphasis, label: { ...node.emphasis?.label, width: Math.max(...rows) } }
    }
  }
}

/** Whether any data item (or a treemap child of one) names its own colorKey. */
/** The width the graph compiler lays a conversion graph out for (`compilers/graph.py: _WIDTH`). */
export const GRAPH_LAYOUT_WIDTH = 690
/** The room the graph compiler leaves above, below and beside the view. */
const GRAPH_MARGIN = 16
/** The tallest a graph's card grows to on a wide screen. */
export const GRAPH_MAX_HEIGHT = 1100

/**
 * The card height for a graph that keeps its proportions (`preserveAspect`):
 * the compiler sized it for `GRAPH_LAYOUT_WIDTH`, so a wider card grows taller
 * in step and the graph fills the width instead of sitting between two empty
 * bands. Other figures keep `height`.
 */
export function fitGraphHeight(option: Record<string, unknown>, width: number, height: number): number {
  const keepsAspect = asList<SeriesEntry>(option.series).some((s) => s?.type === "graph" && s.preserveAspect === true)
  if (!keepsAspect || width <= GRAPH_LAYOUT_WIDTH) return height
  const grown = GRAPH_MARGIN + ((height - GRAPH_MARGIN) * (width - GRAPH_MARGIN)) / (GRAPH_LAYOUT_WIDTH - GRAPH_MARGIN)
  return Math.round(Math.min(GRAPH_MAX_HEIGHT, grown))
}

/** How far a filled map polygon's edge is darkened from its fill. */
const EDGE_SHADE = 0.3
/** The opacity of the ink a shaded map polygon is edged with. */
const EDGE_INK_ALPHA = 0.35

/** The tallest a map's card grows to: a tall, narrow window takes side margins past this. */
export const MAP_MAX_HEIGHT = 900

/**
 * The card height for a map that keeps its window's shape (`windowAspect`,
 * the plot's height over its width, with the `frame` around the plot in px):
 * the plot is as wide as the card less the frame, and as tall as the aspect
 * says, so the window is never letterboxed. Other figures keep `height`.
 */
export function fitMapHeight(option: Record<string, unknown>, width: number, height: number): number {
  const aspect = option.windowAspect
  if (typeof aspect !== "number" || !(aspect > 0)) return height
  const frame = (option.frame ?? {}) as { top?: number; bottom?: number; left?: number; right?: number }
  const plotWidth = Math.max(1, width - (frame.left ?? 0) - (frame.right ?? 0))
  const grown = plotWidth * aspect + (frame.top ?? 0) + (frame.bottom ?? 0)
  return Math.round(Math.min(MAP_MAX_HEIGHT, grown))
}

type BandKey = {
  type?: string
  orient?: string
  left?: unknown
  text?: string[]
  pieces?: Array<{ label?: string }>
  itemWidth?: number
  itemHeight?: number
  itemGap?: number
  textGap?: number
  textStyle?: { fontSize?: number }
}

/** The px a one-row piecewise key takes: each swatch with its label, the end texts, the gaps. */
function bandKeyWidth(key: BandKey): number {
  const font = key.textStyle?.fontSize ?? FONT_SIZE
  const item = key.itemWidth ?? 20
  const gap = key.itemGap ?? 10
  const textGap = key.textGap ?? 5
  const labels = asList<{ label?: string }>(key.pieces).map((piece) => piece.label ?? "")
  const ends = (key.text ?? []).filter(Boolean)
  const parts = [...labels.map((label) => item + textGap + textWidth(label, font)), ...ends.map((end) => textWidth(end, font))]
  return parts.reduce((sum, part) => sum + part, 0) + gap * Math.max(0, parts.length - 1)
}

/** "under 24%" and "42% and over" in fewer words, for a key short of room. */
function compactBand(label: string): string {
  return label.replace(/^under (.+)$/, "< $1").replace(/^(.+) and over$/, "$1+")
}

/**
 * A weather-cell map's key is one row of bands under the map, and ECharts
 * does not wrap it: on a card too narrow for it, it sheds its title first,
 * then the words of its end bands, then size, then the note after the bands.
 */
export function fitBandKeys(option: Record<string, unknown>, width: number) {
  for (const key of asList<BandKey>(option.visualMap)) {
    if (key.type !== "piecewise" || key.orient !== "horizontal") continue
    const room = width - 2 * (typeof key.left === "number" ? key.left : 0)
    const steps: Array<() => void> = [
      () => {
        if (key.text) key.text = [key.text[0] ?? "", ""]
      },
      () => {
        for (const piece of asList<{ label?: string }>(key.pieces)) if (piece.label) piece.label = compactBand(piece.label)
      },
      () => {
        Object.assign(key, { itemWidth: 16, itemHeight: 10, itemGap: 6, textGap: 3 })
        key.textStyle = { ...key.textStyle, fontSize: 11 }
      },
      () => {
        if (key.text) key.text = ["", ""]
      },
    ]
    for (const step of steps) {
      if (bandKeyWidth(key) <= room) break
      step()
    }
  }
}

/** A graph past this many nodes shows only its hubs' and sectors' names at rest. */
export const LABELS_AT_REST = 60

/**
 * A dense graph opens with its component labels hidden (the hubs keep theirs)
 * and marked `detailLabels`, so the roam handler (`graph-sectors.ts`) shows
 * them once the view is zoomed in.
 */
function restStateLabels(entry: SeriesEntry): void {
  const nodes = asList<StyledItem>(entry.data).filter((node) => node?.kind !== "frame")
  if (nodes.length <= LABELS_AT_REST) return
  entry.label = { ...entry.label, show: false }
  entry.detailLabels = true
  for (const node of nodes) {
    if (node.kind === "bus") node.label = { ...node.label, show: true }
  }
}

function itemsCarryColorKey(items: unknown): boolean {
  return asList<StyledItem>(items).some(
    (item) => !!item && typeof item === "object" && (item.colorKey !== undefined || itemsCarryColorKey(item.children)),
  )
}

/**
 * Which dimension each raw name belongs to: what the style's `nameFor` needs
 * to tell a carrier from a network. Read off every colorKey, then off the
 * category axes' members (the encoding names what x and the series carry).
 */
function collectDimensions(option: Record<string, unknown>, encoding: FigureSpec["encoding"]): Map<string, string> {
  const dims = new Map<string, string>()
  const note = (name: unknown, dimension: string | null | undefined) => {
    if (typeof name === "string" && dimension && !dims.has(name)) dims.set(name, dimension)
  }
  const visit = (items: unknown) => {
    for (const item of asList<StyledItem>(items)) {
      if (!item || typeof item !== "object") continue
      const key = item.nameKey ?? item.colorKey
      if (key) note(item.name, key.dimension)
      visit(item.children)
    }
  }
  for (const title of asList<TitleEntry>(option.title)) {
    if (title?.labelKey) note(title.labelKey.value, title.labelKey.dimension)
  }
  const series = asList<SeriesEntry>(option.series)
  for (const entry of series) {
    if (entry.colorKey) note(entry.name, entry.colorKey.dimension)
    visit(entry.data)
  }
  const heatmap = series.some((entry) => entry.type === "heatmap")
  const members = (axis: AxisEntry, dimension: string | null | undefined) => {
    if (axis.type !== "category" || !Array.isArray(axis.data)) return
    for (const entry of axis.data as unknown[]) {
      note(entry && typeof entry === "object" ? (entry as { value?: unknown }).value : entry, dimension)
    }
  }
  // Heatmaps carry time on x and the series on y; every other chart's category
  // axis holds x's members, on whichever axis (horizontal bars use y).
  const categories = encoding?.time ? undefined : encoding?.x
  // an axis may name its own dimension (a comparison's scenarios, a scorecard's indicators)
  const own = (axis: AxisEntry) => (typeof axis.dimension === "string" ? axis.dimension : undefined)
  for (const axis of asList<AxisEntry>(option.xAxis)) members(axis, own(axis) ?? (heatmap ? undefined : categories))
  for (const axis of asList<AxisEntry>(option.yAxis)) members(axis, own(axis) ?? (heatmap ? encoding?.series : categories))
  return dims
}

/**
 * A pie that reads a dataset has no data items to colour, so its slices
 * would take ECharts' palette by index. Turn the encoded rows into named
 * items (the dataset stays bound for the Source view) so each slice gets
 * its carrier's colour like an inline pie.
 */
function materialisePie(series: SeriesEntry, spec: FigureSpec) {
  const datasetId = series.datasetId
  if (series.data !== undefined || typeof datasetId !== "string") return
  const bound = spec.datasets?.[datasetId]
  if (!bound) return
  const encode = (series.encode ?? {}) as { itemName?: unknown; value?: unknown }
  const column = (key: unknown, fallback: number) => {
    const first = Array.isArray(key) ? key[0] : key
    if (typeof first === "number") return first
    if (typeof first === "string") return bound.columns.indexOf(first)
    return fallback
  }
  const nameCol = column(encode.itemName, 0)
  const valueCol = column(encode.value, 1)
  if (nameCol < 0 || valueCol < 0) return
  series.data = bound.rows.map((row) => ({ name: String(row[nameCol]), value: row[valueCol] }))
  delete series.datasetId
  delete series.encode
}

/** A waterfall step's label: its change with its sign, or a total's amount. */
export function stepLabel(data: unknown, divisor: number, format: (value: number) => string = formatCompact): string {
  const item = (data && typeof data === "object" ? data : {}) as { delta?: unknown; total?: unknown }
  if (typeof item.delta !== "number" || !Number.isFinite(item.delta)) return ""
  if (item.total === true) return format(item.delta / divisor)
  return `${item.delta < 0 ? "−" : "+"}${format(Math.abs(item.delta) / divisor)}`
}

/** A short stable name for a map's content, so identical maps share one ECharts registration. */
/** Breaks a hyphenated word that would not fit `width` after its hyphens, since ECharts wraps only at spaces. */
export function breakAtHyphens(name: string, width: number | undefined, fontSize: number): string {
  if (width === undefined || !name.includes("-")) return name
  const fits = (text: string) => text.length * fontSize * 0.55 <= width
  const breakWord = (word: string) => {
    if (fits(word)) return word
    // Greedy: keep hyphenated parts together while they fit the width.
    const parts = word.split(/(?<=-)/)
    const lines: string[] = []
    for (const part of parts) {
      const last = lines[lines.length - 1]
      if (last !== undefined && fits(last + part)) lines[lines.length - 1] = last + part
      else lines.push(part)
    }
    return lines.join("\n")
  }
  return name.split(" ").map(breakWord).join(" ")
}

function hashName(text: string): string {
  let h = 2166136261
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return `map-${(h >>> 0).toString(16)}`
}

const escapeHtml = (text: string) =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")

const formatNumber = (value: unknown): string => {
  if (typeof value !== "number" || !Number.isFinite(value)) return value == null ? "" : String(value)
  return value.toLocaleString("en-US", { maximumFractionDigits: 2 })
}

interface TooltipParams {
  dataType?: string
  seriesIndex?: number
  seriesName?: string
  seriesType?: string
  name?: string
  value?: unknown
  percent?: number
  marker?: string
  axisValueLabel?: string
  axisType?: string
  dimensionNames?: string[]
  encode?: Record<string, number[]>
  data?: unknown
}

/** The numbers of one point; under an axis trigger the header already carries a numeric x. */
function pointValues(p: TooltipParams, axisTriggered = false): unknown[] {
  const value = p.value
  if (!Array.isArray(value)) return [value]
  const numeric = (dims: number[]) => dims.map((d) => value[d]).filter((v) => typeof v === "number")
  if (axisTriggered) {
    const own = numeric([...(p.encode?.value ?? []), ...(p.encode?.y ?? [])])
    if (own.length) return own.slice(0, 1)
  }
  const numbers = numeric([...(p.encode?.value ?? []), ...(p.encode?.y ?? []), ...(p.encode?.x ?? [])])
  if (numbers.length) return numbers.length > 2 ? numbers.slice(0, 1) : numbers
  return value.filter((v) => typeof v === "number")
}

function itemName(p: TooltipParams): string {
  if (p.name) return p.name
  const value = p.value
  if (!Array.isArray(value)) return ""
  // the category a point sits on: its x, or its y when x is the value (a dot row)
  for (const dims of [p.encode?.x, p.encode?.y]) {
    const named = dims?.length ? value[dims[0]] : undefined
    if (typeof named === "string") return named
  }
  return ""
}

/** Category axis entries of the form `{value, note: [ids]}`: the ids related to a category. */
function categoryNotes(axes: AxisEntry[]): Map<string, string[]> {
  const notes = new Map<string, string[]>()
  for (const axis of axes) {
    if (axis.type !== "category" || !Array.isArray(axis.data)) continue
    for (const entry of axis.data as unknown[]) {
      if (!entry || typeof entry !== "object") continue
      const { value, note } = entry as { value?: unknown; note?: unknown }
      if (typeof value === "string" && Array.isArray(note)) notes.set(value, note.filter((n): n is string => typeof n === "string"))
    }
  }
  return notes
}

/** Category axis entries of the form `{value, unit}`: a tick whose quantity or unit differs
 *  from its value axis (a heat pump's COP on an efficiency axis). Per axis, since one id can
 *  sit on several subplots and mean a different quantity on each. */
function categoryUnits(axis: AxisEntry): Map<string, string> {
  const units = new Map<string, string>()
  if (axis.type !== "category" || !Array.isArray(axis.data)) return units
  for (const entry of axis.data as unknown[]) {
    if (!entry || typeof entry !== "object") continue
    const { value, unit } = entry as { value?: unknown; unit?: unknown }
    if (typeof value === "string" && typeof unit === "string" && unit) units.set(value, unit)
  }
  return units
}

/** A data item's `detail`: free text the hover shows under the value (a source, say). */
function itemDetail(p: TooltipParams): string {
  const data = p.data as { detail?: unknown } | null | undefined
  return data && typeof data === "object" && typeof data.detail === "string" ? data.detail : ""
}

/** An item's `share` of its whole as a percentage between `before` and `after`, "" without one. */
export function shareText(data: unknown, before = "", after = ""): string {
  const share = data && typeof data === "object" ? (data as { share?: unknown }).share : undefined
  if (typeof share !== "number" || !Number.isFinite(share)) return ""
  const percent = share * 100
  const digits = percent >= 10 ? 0 : percent >= 1 ? 1 : 2
  return `${before}${percent.toFixed(digits)} %${after}`
}

/** Series types whose series name titles the whole panel, so a hover names the item alone. */
const WHOLE_PART = new Set(["treemap", "pie", "sankey", "graph"])

/** A sankey or graph link's two ends, raw; undefined for anything else. */
function linkEnds(p: TooltipParams): [string, string] | undefined {
  if (p.dataType !== "edge") return undefined
  const data = p.data as { source?: unknown; target?: unknown } | null | undefined
  return typeof data?.source === "string" && typeof data.target === "string" ? [data.source, data.target] : undefined
}

/**
 * "via …": the nodes a sankey node took in when its chain was drawn as one
 * (`members`), by display name, leaving out any that reads like the node.
 */
function viaText(data: unknown, nameFor: (raw: string) => string): string {
  const item = (data && typeof data === "object" ? data : {}) as { name?: unknown; members?: unknown }
  if (!Array.isArray(item.members)) return ""
  const own = typeof item.name === "string" ? nameFor(item.name) : ""
  const names = [
    ...new Set(item.members.filter((m): m is string => typeof m === "string").map(nameFor)),
  ].filter((n) => n !== own)
  return names.length ? `via ${names.join(", ")}` : ""
}

/** What a hover card knows of its chart beyond each point's own params. */
interface TooltipContext {
  /** The series under the pointer, lettered bold in an axis card. */
  hovered?: () => number | undefined
  /** Whether the point is a segment of a stacked bar, whose card names it alone. */
  stacked?: (p: TooltipParams) => boolean
}

/**
 * A tooltip with display names and the value axis unit beside each number. A
 * figure-carried template keeps its own wording: `{c}` the plain number,
 * `{q}` the amount in the chart's unit, scaled as every other hover's.
 */
function tooltipFormatter(
  template: string | undefined,
  unitFor: (p: TooltipParams) => string,
  nameFor: FigureStyle["nameFor"],
  noteFor: (value: string) => string = () => "",
  roleOf: (p: TooltipParams) => string | undefined = () => undefined,
  context: TooltipContext = {},
) {
  const muted = (text: string) => `<span style="opacity:.65;font-size:.9em">${escapeHtml(text)}</span>`
  // Each name once, as the chart letters it: the raw id stays in the Source view.
  const shown = (raw: string) => escapeHtml(nameFor(raw))
  const fill = (p: TooltipParams, axisTriggered = false) => {
    const role = roleOf(p)
    const data = (p.data && typeof p.data === "object" ? p.data : {}) as Record<string, unknown>
    if (role === "scorecard") return scorecardTip(data, shown)
    // a waterfall step reads its signed change, not the height it is drawn with
    const values = role === "step" && typeof data.delta === "number" ? [data.delta] : pointValues(p, axisTriggered)
    const number = values.map(formatNumber).join(" / ")
    // an amount reads under four digits, three significant ones as the
    // chart's own labels letter it: 12,345 MW is 12.3 GW, 1.06e9 t_co2 is
    // 1.06 Gt CO₂, and a unit the prefix cannot move (money) takes a word
    // step, 15.6 bn EUR
    const amountOf = (unit: string) => {
      const numbers = values.every((v) => typeof v === "number") ? (values as number[]) : undefined
      if (unit && numbers && isScalable(unit)) {
        const scale = axisScale(Math.max(...numbers.map((v) => Math.abs(v))), unit)
        const scaled = numbers.map((v) => formatCompact(v / scale.divisor)).join(" / ")
        return `<b>${scaled}</b> ${escapeHtml(scale.unit)}`
      }
      if (unit && numbers) return `<b>${numbers.map(formatWords).join(" / ")}</b> ${escapeHtml(displayUnit(unit))}`
      return `<b>${number}</b>${unit ? ` ${escapeHtml(displayUnit(unit))}` : ""}`
    }
    // a treemap's, pie's, sankey's or graph's series name is its panel's title, drawn already
    const series = role === "step" || WHOLE_PART.has(p.seriesType ?? "") ? "" : shown(p.seriesName ?? "")
    const ends = linkEnds(p)
    const name = ends ? `${shown(ends[0])} → ${shown(ends[1])}` : shown(itemName(p))
    if (template) {
      return template
        // a template names its series where it asks to: a map pie's site
        .replace(/\{a\}/g, shown(p.seriesName ?? ""))
        .replace(/\{b\}/g, name)
        .replace(/\{c\}/g, number)
        .replace(/\{q\}/g, () => amountOf(unitFor(p)))
        .replace(/\{d\}/g, p.percent == null ? "" : formatNumber(p.percent))
        .replace(/\n/g, "<br/>")
    }
    const amount = amountOf(unitFor(p))
    const detail = itemDetail(p)
    const via = viaText(data, nameFor)
    const tail = [detail, via].filter(Boolean).map((line) => `<br/>${muted(line)}`).join("")
    if (p.percent != null) return `${p.marker ?? ""}${name} ${amount} (${formatNumber(p.percent)}%)${tail}`
    const share = shareText(p.data, " (", ")")
    // a stack's segment: its bar's category over the segment alone
    if (!axisTriggered && series && name && context.stacked?.(p)) return `${name}<br/>${p.marker ?? ""}${series} ${amount}${share}${tail}`
    const label = !axisTriggered && series && name && series !== name ? `${series} · ${name}` : series || name
    return `${p.marker ?? ""}${label ? `${label} ` : ""}${amount}${share}${tail}`
  }
  // a row of an axis card, bold while its series is under the pointer
  const row = (p: TooltipParams) => {
    const text = fill(p, true)
    if (!text || p.seriesIndex === undefined) return text && `<div>${text}</div>`
    const bold = context.hovered?.() === p.seriesIndex ? ` style="font-weight:600"` : ""
    return `<div ${SERIES_ROW}="${p.seriesIndex}"${bold}>${text}</div>`
  }
  return (params: TooltipParams | TooltipParams[]) => {
    if (!Array.isArray(params)) return fill(params)
    // a footing or a range rule is drawing, not data
    params = params.filter((p) => !SILENT_ROLES.has(roleOf(p) ?? ""))
    if (!params.length) return ""
    const first = params[0]
    const raw = first.axisValueLabel ?? ""
    // ECharts reports the axis as "xAxis.category" / "yAxis.category".
    const category = first.axisType?.includes("category") ?? false
    const note = category ? noteFor(raw) : ""
    const header = category ? shown(raw) : escapeHtml(raw)
    return [note ? `${header} ${muted(`for ${note}`)}` : header, ...params.map(row)].filter(Boolean).join("")
  }
}

/** A scorecard cell's hover: the indicator, the scenario, its value and its change against the reference. */
function scorecardTip(data: Record<string, unknown>, shown: (raw: string) => string): string {
  const row = typeof data.indicator === "string" ? data.indicator : ""
  const scenario = typeof data.network === "string" ? data.network : ""
  const raw = typeof data.raw === "number" ? data.raw : undefined
  const unit = typeof data.unit === "string" ? data.unit : ""
  const change = typeof data.change === "number" ? data.change : undefined
  const amount = raw === undefined ? "" : `<b>${escapeHtml(formatQuantity(raw, unit))}</b>`
  const delta =
    change === undefined ? "" : `<br/>${change >= 0 ? "+" : "−"}${formatNumber(Math.abs(change))}% against the reference`
  return `${escapeHtml(row)} · ${shown(scenario)}<br/>${amount}${delta}`
}

/** Series roles the palette never colours: the house style inks them. */
const UNCOLOURED_ROLES = new Set(["total", "base", "range"])
/** Series roles an axis tooltip leaves out. */
const SILENT_ROLES = new Set(["base", "range"])

type Styled = Record<string, unknown>

/** Fills `key` of `box` with `color` unless the option already coloured it. */
function tint(box: Styled, key: string, color: string) {
  const current = (box[key] ?? {}) as Styled
  if (current.color === undefined) box[key] = { ...current, color }
}

/** A treemap's level bands and the gaps between cells (the border colour) take the card ground, the header text the theme ink. */
function themeTreemap(entry: Styled, theme: ChartTheme) {
  tint(entry, "upperLabel", theme.ink)
  const ground = (box: Styled) => {
    const style = (box.itemStyle ?? {}) as Styled
    if (style.color === undefined) style.color = theme.surface
    if (style.borderColor === undefined) style.borderColor = theme.surface
    box.itemStyle = style
  }
  ground(entry)
  for (const level of asList<Styled>(entry.levels)) ground(level)
}

/** The colour a context role takes: a road's casing is cut from the card ground, the rest from the map tokens. */
function mapColour(role: string, theme: ChartTheme): string | undefined {
  if (role.endsWith("Casing")) return theme.surface
  return theme.map?.[role as keyof MapTokens]
}

/**
 * A resource map's context series in its role's colour: an area fills with it,
 * a line strokes with it, a town is a dot of it on a halo of the card ground
 * with its name in ink.
 */
function themeContext(entry: Styled, role: string, theme: ChartTheme) {
  const color = mapColour(role, theme)
  if (color === undefined) return
  if (entry.type === "map") {
    entry.itemStyle = { ...(entry.itemStyle as Styled), color, areaColor: color, borderColor: color }
  } else if (entry.type === "lines") {
    entry.lineStyle = { ...(entry.lineStyle as Styled), color }
  } else {
    entry.itemStyle = { ...(entry.itemStyle as Styled), color, borderColor: theme.surface }
    entry.label = { ...(entry.label as Styled), color: theme.ink, textBorderColor: theme.surface }
  }
}

/**
 * The theme's chrome: ink for text and legends, muted axis labels and names,
 * hairline grid and axis lines, and the ramp a heatmap's visualMap colours by
 * (`colorKey.value` names which: sequential, or diverging once data crosses zero).
 */
function applyTheme(option: Record<string, unknown>, theme: ChartTheme) {
  tint(option, "textStyle", theme.ink)
  for (const axis of [...asList<Styled>(option.xAxis), ...asList<Styled>(option.yAxis)]) {
    tint(axis, "axisLabel", theme.muted)
    tint(axis, "nameTextStyle", theme.muted)
    const line = (axis.axisLine ?? {}) as Styled
    tint(line, "lineStyle", theme.axis)
    axis.axisLine = line
    const split = (axis.splitLine ?? {}) as Styled
    tint(split, "lineStyle", theme.grid)
    axis.splitLine = split
  }
  for (const legend of asList<Styled>(option.legend)) tint(legend, "textStyle", theme.ink)
  for (const title of asList<Styled>(option.title)) tint(title, "textStyle", theme.ink)
  // Land is a step off the ground, not ECharts' mid-grey, and the border a hairline;
  // a resource map's land is the window itself, in its context colour.
  // A geo naming a `borderRole` (the model regions) is edged in that role's colour.
  for (const geo of asList<Styled & { mapRole?: string; borderRole?: string }>(option.geo)) {
    const item = (geo.itemStyle ?? {}) as Styled
    const context = geo.mapRole ? mapColour(geo.mapRole, theme) : undefined
    if (context !== undefined) {
      item.areaColor = context
      item.borderColor = context
    }
    const edge = geo.borderRole ? mapColour(geo.borderRole, theme) : undefined
    if (edge !== undefined && item.borderColor === undefined) item.borderColor = edge
    if (item.areaColor === undefined) item.areaColor = theme.land
    if (item.borderColor === undefined) item.borderColor = theme.landBorder
    if (item.borderWidth === undefined) item.borderWidth = 0.5
    geo.itemStyle = item
  }
  // A sankey names its nodes beside the bars, on the page ground.
  for (const entry of asList<Styled & { mapRole?: string }>(option.series)) {
    if (entry.type === "sankey") tint(entry, "label", theme.ink)
    if (entry.type === "treemap") themeTreemap(entry, theme)
    if (entry.mapRole) {
      themeContext(entry, entry.mapRole, theme)
      continue
    }
    // Polygons of a map series shaded by a visualMap part on an edge of translucent ink,
    // darker than any step of the ramp; a series with its own fill was edged when it was coloured.
    if (entry.type === "map") {
      const item = (entry.itemStyle ?? {}) as Styled
      // a choropleth's regions part on seams of the card ground
      if (entry.regionEdge === "surface" && item.borderColor === undefined) item.borderColor = theme.surface
      if (item.borderColor === undefined) {
        item.borderColor = item.color === undefined ? withAlpha(theme.ink, EDGE_INK_ALPHA) : theme.surface
      }
      entry.itemStyle = item
    }
    // Plants and substations on a map, and a network map's pies: a hairline of the card ground around each.
    if (entry.type === "scatter" || (entry.type === "pie" && entry.coordinateSystem === "geo")) {
      const item = (entry.itemStyle ?? {}) as Styled
      if (item.borderColor === undefined && typeof item.borderWidth === "number" && item.borderWidth > 0) {
        item.borderColor = theme.surface
      }
      entry.itemStyle = item
    }
  }
  for (const map of asList<Styled & { colorKey?: ColorKey }>(option.visualMap)) {
    if (map.type === "piecewise") {
      // the bands are the map's key: their labels read in ink
      themeBands(map, theme)
      tint(map, "textStyle", theme.ink)
      continue
    }
    const ramp = map.colorKey?.value === "diverging" ? theme.diverging : theme.sequential
    const inRange = (map.inRange ?? {}) as Styled
    if (inRange.color === undefined) map.inRange = { ...inRange, color: ramp }
    // The colourbar reads the controller's range, which falls back to inRange: pin it to the same ramp as the cells.
    const controller = (map.controller ?? {}) as Styled
    const controllerRange = (controller.inRange ?? {}) as Styled
    if (controllerRange.color === undefined) {
      map.controller = { ...controller, inRange: { ...controllerRange, color: (map.inRange as Styled).color } }
    }
    tint(map, "textStyle", theme.muted)
  }
  colourRegions(option, theme)
}

/** A visualMap piece's bounds, as ECharts reads them. */
type Piece = Styled & { lt?: number; lte?: number; gt?: number; gte?: number; color?: string }

/** The first piece whose bounds hold `value`, as ECharts picks it; undefined when none does. */
export function pieceFor(pieces: Piece[], value: number): Piece | undefined {
  return pieces.find(
    (p) =>
      (p.lt === undefined || value < p.lt) &&
      (p.lte === undefined || value <= p.lte) &&
      (p.gt === undefined || value > p.gt) &&
      (p.gte === undefined || value >= p.gte),
  )
}

/**
 * The regions of a choropleth (a map series a piecewise visualMap colours):
 * each printed value reads against its band as a weather cell's does (white
 * on a dark band, the card ground on a light band of the dark theme's ramps,
 * else ink), and a hovered region keeps its band's fill, only its edge
 * thickening in ink.
 */
function colourRegions(option: Record<string, unknown>, theme: ChartTheme) {
  const series = asList<Styled>(option.series)
  const dark = isDarkTheme(theme)
  for (const map of asList<Styled>(option.visualMap)) {
    if (map.type !== "piecewise") continue
    const pieces = asList<Piece>(map.pieces)
    for (const index of asList<number>(map.seriesIndex)) {
      const entry = series[index]
      if (entry?.type !== "map") continue
      const emphasis = (entry.emphasis ?? {}) as Styled
      emphasis.itemStyle = { ...(emphasis.itemStyle as Styled), borderColor: theme.ink }
      entry.emphasis = emphasis
      for (const item of asList<Styled>(entry.data)) {
        const value = typeof item.value === "number" ? item.value : undefined
        const fill = value === undefined ? undefined : pieceFor(pieces, value)?.color
        if (fill === undefined) continue
        const own = (item.emphasis ?? {}) as Styled
        item.emphasis = { ...own, itemStyle: { ...(own.itemStyle as Styled), areaColor: fill } }
        const label = item.label as Styled | undefined
        if (label?.show !== true) continue
        const ink = !dark && isDarkColour(fill) ? CELL_LABEL_ON_DARK : dark && !isDarkColour(fill) ? theme.surface : theme.ink
        item.label = { ...label, color: ink }
        const hover = (item.emphasis as Styled).label as Styled | undefined
        if (hover) (item.emphasis as Styled).label = { ...hover, color: ink }
      }
    }
  }
}

/**
 * The bands of a piecewise visualMap (a weather-cell raster): each piece takes
 * a step of the ramp `colorKey.value` names (`ramp:onwind` from the theme's
 * `ramps`, else the sequential ramp), a piece tagged with a `mapRole` (the
 * excluded cells) its map token. A piece coloured by the compiler keeps it.
 */
function themeBands(map: Styled & { colorKey?: ColorKey }, theme: ChartTheme) {
  const key = map.colorKey?.value ?? ""
  const name = key.startsWith("ramp:") ? key.slice(5) : undefined
  const ramp = (name && theme.ramps?.[name]) ?? (key === "diverging" ? theme.diverging : theme.sequential)
  const pieces = asList<Styled & { mapRole?: string }>(map.pieces)
  const banded = pieces.filter((piece) => !piece.mapRole)
  for (const [i, piece] of banded.entries()) {
    if (piece.color !== undefined) continue
    const step = banded.length <= 1 ? ramp.length - 1 : Math.round((i * (ramp.length - 1)) / (banded.length - 1))
    piece.color = ramp[step]
  }
  for (const piece of pieces) {
    if (piece.mapRole && piece.color === undefined) piece.color = mapColour(piece.mapRole, theme)
  }
}

/** Whether a `#rrggbb` colour is darker than mid-grey; any other notation counts as light. */
function isDarkColour(hex: string): boolean {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex)
  if (!match) return false
  const [r, g, b] = match.slice(1).map((v) => parseInt(v, 16))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 128
}

/** Whether a theme is the dark one: its card ground is darker than mid-grey. */
function isDarkTheme(theme: ChartTheme | undefined): boolean {
  return isDarkColour(theme?.surface ?? "#ffffff")
}

/** How a custom series' item is drawn: the ECharts `renderItem` signature, kept loose. */
type RenderApi = {
  value: (dim: number) => number
  coord: (point: number[]) => number[]
  visual: (kind: "color") => string
}
type RenderParams = { dataIndex: number }
type RenderItem = (params: RenderParams, api: RenderApi) => Record<string, unknown>

/** The value label printed in a weather cell: small and bold, white on a dark band, ink on a light one. */
const CELL_LABEL_FONT = "600 10.5px system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
const CELL_LABEL_ON_DARK = "#ffffff"
const CELL_LABEL_INSET = 3
/** The width and height in px a cut cell needs to keep its number. */
const CELL_LABEL_ROOM = [22, 16]

/**
 * One rectangle per weather cell (`customKind: "cells"`): the cell's corners
 * through the geo, the fill from the visualMap's bands, its opacity from the
 * item (a faded cell has no open land), a hairline of the card ground, and
 * the value printed at the top-left when the item carries a label, in white
 * on a dark band and in ink on a light one.
 */
export function cellsRenderer(entry: SeriesEntry, theme: ChartTheme | undefined): RenderItem {
  const items = asList<{ label?: unknown }>(entry.data)
  const half = (typeof entry.cellSize === "number" ? entry.cellSize : 0.3) / 2
  const border = typeof entry.cellBorder === "number" ? entry.cellBorder : 0.8
  const ground = theme?.surface ?? "#ffffff"
  const ink = theme?.ink ?? "#1f1f1f"
  const dark = isDarkTheme(theme)
  const frame = asList<number>(entry.cellWindow)
  return (params, api) => {
    const lon = api.value(0)
    const lat = api.value(1)
    const opacity = api.value(3)
    let [x0, y0] = api.coord([lon - half, lat + half])
    let [x1, y1] = api.coord([lon + half, lat - half])
    // a custom series is not clipped to its geo: the cells stop at the window's edge
    if (frame.length === 4) {
      const [left, top] = api.coord([frame[0], frame[1]])
      const [right, bottom] = api.coord([frame[2], frame[3]])
      ;[x0, x1] = [Math.max(x0, left), Math.min(x1, right)]
      ;[y0, y1] = [Math.max(y0, top), Math.min(y1, bottom)]
      if (x1 <= x0 || y1 <= y0) return { type: "group", children: [] }
    }
    const fill = api.visual("color")
    const rect = {
      type: "rect",
      shape: { x: x0, y: y0, width: x1 - x0, height: y1 - y0 },
      style: { fill, stroke: ground, lineWidth: border, opacity: Number.isFinite(opacity) ? opacity : 1 },
    }
    const label = items[params.dataIndex]?.label
    // a cell cut down to a sliver by the window's edge keeps no number
    const roomy = x1 - x0 >= CELL_LABEL_ROOM[0] && y1 - y0 >= CELL_LABEL_ROOM[1]
    if (typeof label !== "string" || label === "" || !roomy) return rect
    const text = {
      type: "text",
      silent: true,
      style: {
        text: label,
        x: x0 + CELL_LABEL_INSET,
        y: y0 + CELL_LABEL_INSET,
        font: CELL_LABEL_FONT,
        // the dark theme's ramps run light at the top, so its ink is light already
        fill: !dark && isDarkColour(fill) ? CELL_LABEL_ON_DARK : dark && !isDarkColour(fill) ? ground : ink,
        align: "left",
        verticalAlign: "top",
      },
    }
    return { type: "group", children: [rect, text] }
  }
}

/**
 * An image pinned to its lon/lat box (`customKind: "image"`): one data item
 * `[west, north, east, south]` with a `light` and a `dark` data URL, the
 * theme picking which; drawn with an explicit size so the SVG renderer needs
 * no loaded image to measure it.
 */
export function imageRenderer(entry: SeriesEntry, theme: ChartTheme | undefined): RenderItem {
  const items = asList<{ value?: unknown; light?: unknown; dark?: unknown }>(entry.data)
  const dark = isDarkTheme(theme)
  return (params, api) => {
    const item = items[params.dataIndex]
    const box = asList<number>(item?.value)
    const [x0, y0] = api.coord([box[0], box[1]])
    const [x1, y1] = api.coord([box[2], box[3]])
    const image = dark ? item?.dark : item?.light
    return {
      type: "image",
      silent: true,
      style: { image: typeof image === "string" ? image : "", x: x0, y: y0, width: x1 - x0, height: y1 - y0 },
    }
  }
}

/** Gives every `custom` series of a resource map its renderer; the option's JSON carries none. */
function attachRenderers(option: Record<string, unknown>, theme: ChartTheme | undefined) {
  for (const entry of asList<SeriesEntry>(option.series)) {
    if (entry.type !== "custom" || entry.renderItem !== undefined) continue
    if (entry.customKind === "cells") entry.renderItem = cellsRenderer(entry, theme)
    else if (entry.customKind === "image") entry.renderItem = imageRenderer(entry, theme)
  }
}

/** A visualMap's end labels: thousands separators, then the unit the spec names. */
function formatVisualMaps(option: Record<string, unknown>) {
  for (const map of asList<Styled & { unit?: unknown }>(option.visualMap)) {
    const unit = typeof map.unit === "string" && map.unit !== "" ? ` ${map.unit}` : ""
    delete map.unit
    // a piecewise map labels its own pieces
    if (map.type === "piecewise") continue
    if (map.formatter === undefined) map.formatter = (value: number) => `${formatNumber(value)}${unit}`
  }
}

/** The width in px a figure needs at the least (a deep flow diagram's columns); 0 when it fits any card. */
export function figureMinWidth(option: Record<string, unknown>): number {
  return typeof option.minWidth === "number" && option.minWidth > 0 ? option.minWidth : 0
}

/** The colourings an option can be flipped between, and the one it opens in; none for a single colouring. */
export function figureColorings(option: Record<string, unknown>): { options: string[]; initial: string } | undefined {
  const options = option.colorings
  if (!Array.isArray(options) || options.length < 2) return undefined
  const names = options.filter((o): o is string => typeof o === "string")
  const initial = typeof option.coloring === "string" && names.includes(option.coloring) ? option.coloring : names[0]!
  return { options: names, initial }
}

/**
 * Every node's and edge's `colorKey` set to its `colorKeys[coloring]`, so the
 * rest of the binding colours by it; an item without one keeps its own.
 */
function applyColoring(option: Record<string, unknown>, coloring: string | undefined): void {
  if (coloring === undefined || !figureColorings(option)?.options.includes(coloring)) return
  option.coloring = coloring
  for (const entry of asList<SeriesEntry>(option.series)) {
    for (const item of [
      ...asList<StyledItem>(entry.data),
      ...asList<StyledItem>(entry.links),
      ...asList<StyledItem>(entry.returns),
    ]) {
      const key = item?.colorKeys?.[coloring]
      if (key) item.colorKey = key
    }
  }
}

/** Binds `spec` for `style` and `layout.width`, returning the option, maps and the grown height. */
export function bindFigure(spec: FigureSpec, style: FigureStyle, layout: FigureLayout = {}): BoundFigure {
  const option = structuredClone(spec.option)
  applyColoring(option, layout.coloring)
  const { colorFor } = style
  const dims = collectDimensions(option, spec.encoding)
  // A sankey node renamed off its carrier (`urban central heat load`, `gas
  // supply`, `battery net charge`) shows its carrier's display name with the
  // same suffix ("Hydrogen load"), so the carrier's display name reaches every node.
  const renamedNodes = new Map<string, { raw: string; dimension: string; suffix: string }>()
  for (const entry of asList<SeriesEntry>(option.series)) {
    if (entry.type !== "sankey") continue
    for (const node of asList<StyledItem>(entry.data)) {
      const key = node?.nameKey ?? node?.colorKey
      if (!node?.name || !key || node.name === key.value || !node.name.startsWith(key.value)) continue
      renamedNodes.set(node.name, { raw: key.value, dimension: key.dimension, suffix: node.name.slice(key.value.length) })
    }
  }
  // Two ids the naming convention letters alike in one chart (`low voltage`
  // and `electricity distribution grid`, both "Distribution grid") keep the
  // names they had before it, so no two marks of one chart read the same.
  const clashing = new Set<string>()
  if (style.plainNameFor) {
    const owner = new Map<string, string>()
    for (const [name, dimension] of dims) {
      const shown = style.nameFor(name, dimension)
      const other = owner.get(shown)
      if (other === undefined) owner.set(shown, name)
      else if (other !== name) clashing.add(name).add(other)
    }
  }
  const display = (name: string, dimension?: string) =>
    clashing.has(name) && style.plainNameFor ? style.plainNameFor(name, dimension) : style.nameFor(name, dimension)
  const nameFor = (name: string) => {
    const part = renamedNodes.get(name)
    if (part) return `${display(part.raw, part.dimension)}${part.suffix}`
    return display(name, dims.get(name))
  }

  for (const dataset of asList<DatasetEntry>(option.dataset)) {
    if (!dataset.id || dataset.source !== undefined) continue
    const bound = spec.datasets?.[dataset.id]
    if (!bound) throw new Error(`figure references unknown dataset "${dataset.id}"`)
    // Intentionally aliases `bound`'s rows/columns arrays rather than deep-
    // cloning them: `option` itself is a fresh structuredClone above, so
    // sharing the underlying row data with `spec.datasets` is safe (nothing
    // here mutates a row or column in place) and skips copying a dataset
    // that can be the bulk of a figure's payload.
    dataset.source = [bound.columns, ...bound.rows]
  }

  // ECharts cannot drop a map registration, so identical maps share a content hash.
  const maps: Record<string, unknown> = {}
  const renamed = new Map<string, string>()
  for (const [name, geojson] of Object.entries(spec.maps ?? {})) {
    const hashed = hashName(JSON.stringify(geojson))
    maps[hashed] = geojson
    renamed.set(name, hashed)
  }
  for (const geo of asList<{ map?: string }>(option.geo)) {
    if (geo.map && renamed.has(geo.map)) geo.map = renamed.get(geo.map)
  }

  const series = asList<SeriesEntry>(option.series)
  // A series a visualMap shades takes its colours from the ramp, not from a name.
  const shaded = new Set<number>()
  for (const map of asList<{ seriesIndex?: unknown }>(option.visualMap)) {
    for (const i of asList<number>(map.seriesIndex)) if (typeof i === "number") shaded.add(i)
  }
  for (const [index, entry] of series.entries()) {
    if (entry.type === "map" && entry.map && renamed.has(entry.map)) entry.map = renamed.get(entry.map)
    if (shaded.has(index)) continue
    // a comparison's totals, footings and range rules take the house style's ink, never a palette hue
    if (typeof entry.role === "string" && UNCOLOURED_ROLES.has(entry.role)) continue
    if (entry.type === "pie") materialisePie(entry, spec)
    const perItem =
      entry.type === "pie" ||
      entry.type === "sankey" ||
      entry.colorBy === "data" ||
      itemsCarryColorKey(entry.data)
    if (perItem) {
      colourItems(entry.data, colorFor, entry.type === "treemap")
    } else if (entry.name && !entry.mapRole && !hasOwnColor(entry)) {
      const color = entry.colorKey ? colorFor(entry.colorKey.value, entry.colorKey.dimension) : colorFor(entry.name)
      if (color && entry.type === "map") {
        // A map series fills its regions with `color` and the rest of its map with `areaColor`, and
        // the legend swatch reads `color`; its edge is the same hue a step darker, so neighbouring
        // polygons part; one drawn hollow (its own areaColor) takes the hue on its border.
        const style = (entry.itemStyle ?? {}) as { areaColor?: unknown; borderColor?: unknown }
        if (style.areaColor === undefined) {
          entry.itemStyle = { ...style, color, areaColor: color, borderColor: style.borderColor ?? shade(color, EDGE_SHADE) }
        } else entry.itemStyle = { ...style, color: style.areaColor, borderColor: style.borderColor ?? color }
      } else if (color) {
        entry.itemStyle = { ...entry.itemStyle, color }
        if (entry.type === "line") {
          entry.lineStyle = { ...entry.lineStyle, color }
          if (entry.areaStyle) entry.areaStyle = { ...entry.areaStyle, color }
        }
      }
    }
    // Edges of a graph or sankey name the carrier they carry: a colorKey, or the older `carrier`.
    for (const link of [...asList<GraphLink>(entry.links), ...asList<GraphLink>(entry.returns)]) {
      if (link.lineStyle?.color !== undefined) continue
      const color = link.colorKey
        ? colorFor(link.colorKey.value, link.colorKey.dimension)
        : typeof link.carrier === "string"
          ? colorFor(link.carrier)
          : undefined
      if (color) link.lineStyle = { ...link.lineStyle, color }
    }
    // A graph's sector regions take their sector's hue; the client draws them.
    for (const region of asList<GraphLink>(entry.sectors)) {
      if (region.color !== undefined || !region.colorKey) continue
      const color = colorFor(region.colorKey.value, region.colorKey.dimension)
      if (color) region.color = color
    }
    if (entry.type === "graph") restStateLabels(entry)
    const named =
      entry.type === "pie" || entry.type === "sankey" || entry.type === "treemap" || entry.type === "graph"
    // A bare `{b}` template is the raw id: bind it to the display name like an unset formatter.
    const rawTemplate = (formatter: unknown) => formatter === undefined || formatter === "{b}"
    if (named && rawTemplate(entry.label?.formatter)) {
      // A sankey node carries its amount on a second row in the house style's `amount` rich
      // style (smaller, muted); its return arcs letter name and amount on one line.
      // A treemap cell carries its amount and its share of the panel the same way.
      const amount =
        entry.type === "sankey" && entry.amounts !== false
          ? (value: unknown) => (typeof value === "number" ? `\n{amount|${formatQuantity(value, spec.unit)}}` : "")
          : entry.type === "treemap"
            ? (value: unknown, data?: unknown) =>
                typeof value === "number"
                  ? `\n{amount|${formatQuantity(value, spec.unit)}${shareText(data, " · ")}}`
                  : ""
            : () => ""
      // a graph's nodes are carriers whatever hue they take, so they read by their carrier name;
      // a sankey's wrap onto two lines of the column room `fitSankeyLabels` gives them
      const sankey = entry
      const nodeName =
        entry.type === "graph"
          ? (name: string) => style.nameFor(name, "carrier")
          : entry.type === "sankey"
            ? (name: string) => {
                const room = typeof sankey.label?.width === "number" ? sankey.label.width : Infinity
                return wrapLabel(nameFor(name), room, room < SANKEY_THREE_LINES ? 3 : 2)
              }
            : nameFor
      entry.label = {
        ...entry.label,
        formatter: (p: { name?: string; value?: unknown; data?: unknown }) =>
          `${nodeName(p.name ?? "")}${amount(p.value, p.data)}`,
      }
    }
    if (entry.type === "sankey") {
      for (const arc of asList<{ source?: unknown; value?: unknown; label?: unknown }>(entry.returns)) {
        // the amount alone: the arc leaves a node that already carries the name
        if (arc.label !== undefined || typeof arc.source !== "string") continue
        arc.label = typeof arc.value === "number" ? formatQuantity(arc.value, spec.unit) : ""
      }
    }
    if (entry.type === "treemap" && rawTemplate(entry.upperLabel?.formatter)) {
      entry.upperLabel = {
        ...entry.upperLabel,
        formatter: (p: { name?: string; data?: unknown }) => `${nameFor(p.name ?? "")}${shareText(p.data, "  {share|", "}")}`,
      }
    }
  }

  for (const title of asList<TitleEntry>(option.title)) {
    if (title?.labelKey) title.text = nameFor(title.labelKey.value)
  }

  // A legend says what the colours mean; with one series the title does, so it goes.
  const kept = asList<LegendBox>(option.legend).filter((legend) => legendNames(legend, series).length >= 2)
  if (kept.length === 0) delete option.legend
  else option.legend = Array.isArray(option.legend) ? kept : kept[0]
  const legends = asList<LegendBox & { formatter?: unknown }>(option.legend)
  for (const legend of legends) {
    if (legend.formatter === undefined) legend.formatter = (name: string) => nameFor(name)
    // A legend kept above the chart pages rather than wrap over the plot.
    if (legend.type === undefined && !isBottomLegend(legend)) legend.type = "scroll"
  }
  const topLegend = legends.some((legend) => !isBottomLegend(legend))

  const axes = [...asList<AxisEntry>(option.xAxis), ...asList<AxisEntry>(option.yAxis)]
  const notes = categoryNotes(axes)
  const unitsOf = new Map(axes.map((axis) => [axis, categoryUnits(axis)]))
  const noteFor = (value: string) => {
    const ids = notes.get(value)
    return ids?.length ? ids.map(nameFor).join(", ") : ""
  }
  // One tick scale per value axis: the prefix its largest magnitude calls for
  // moves into the axis name (2e7 under "t_co2" reads 20 under "Mt CO₂"); the
  // tooltip keeps the raw unit and scales each amount on its own.
  const magnitudes = axisMagnitudes(option, asList<AxisEntry>(option.xAxis), asList<AxisEntry>(option.yAxis))
  const rawUnits = new Map<AxisEntry, string>()
  const scales = new Map<AxisEntry, { divisor: number; unit: string }>()
  for (const axis of axes) {
    if (axis.type === "value" || axis.type === "log") {
      // a panel past the first hides its name ("") but reads in the chart's unit
      const unit = axis.name === "" ? (spec.unit ?? "") : axis.name
      const magnitude = magnitudes.get(axis) ?? 0
      const scale = axisScale(magnitude, unit)
      rawUnits.set(axis, unit ?? "")
      scales.set(axis, scale)
      if (axis.name) axis.name = scale.unit
      if (axis.axisLabel?.formatter === undefined) {
        // a unit no prefix moves (money, none) letters its large ticks in words
        const words = !(unit && isScalable(unit)) && magnitude >= WORD_TICKS
        const format = words ? formatTickWords : (value: number) => formatTick(value / scale.divisor)
        axis.axisLabel = {
          ...axis.axisLabel,
          // a broken axis (a waterfall of small steps) letters where the scale
          // resumes; the foot the break starts from is no value worth reading
          formatter: (value: number, _index?: number, extra?: { break?: { type?: string } }) =>
            extra?.break?.type === "start" ? "" : format(value),
        }
      }
    }
    if (axis.type === "category" && axis.axisLabel?.formatter === undefined) {
      const label = axis.axisLabel as { width?: unknown; fontSize?: unknown } | undefined
      const width = typeof label?.width === "number" ? label.width : undefined
      const fontSize = typeof label?.fontSize === "number" ? label.fontSize : 12
      // Plain text on purpose: a rich-text label would switch off ECharts'
      // width-based word wrapping for the whole label.
      const units = unitsOf.get(axis) ?? new Map<string, string>()
      axis.axisLabel = {
        ...axis.axisLabel,
        formatter: (value: unknown) => {
          const name = breakAtHyphens(nameFor(String(value)), width, fontSize)
          const note = noteFor(String(value))
          const unit = units.get(String(value))
          return [name, note && `(${note})`, unit && `[${unit}]`].filter(Boolean).join("\n")
        },
      }
    }
  }

  // Unit is the name of the value axis the series reads, y axes first so a named numeric x axis never wins.
  const xAxes = asList<AxisEntry>(option.xAxis)
  const yAxes = asList<AxisEntry>(option.yAxis)
  const isValue = isValueAxis
  const valueAxisNames = [...yAxes, ...xAxes].filter(isValue).map((a) => rawUnits.get(a) ?? a.name ?? "")
  // A tick's own unit wins over its value axis name: the category is the
  // axis-triggered header, or the point's own category value.
  const tickUnit = (p: TooltipParams, category: AxisEntry | undefined) => {
    const units = category && unitsOf.get(category)
    if (!units?.size) return undefined
    const raw = p.axisValueLabel ?? (Array.isArray(p.value) ? p.value[0] : p.name)
    return units.get(String(raw ?? ""))
  }
  const unitFor = (p: TooltipParams) => {
    if (p.seriesType === "treemap" || p.seriesType === "sankey") return spec.unit ?? ""
    const entry = p.seriesIndex === undefined ? undefined : series[p.seriesIndex]
    // a map's pies, regions and points read the map's own unit
    if (entry?.coordinateSystem === "geo" || entry?.type === "map") return spec.unit ?? ""
    if (p.seriesType === "pie") return ""
    if (entry) {
      const y = yAxes[axisIndex(entry.yAxisIndex)]
      const x = xAxes[axisIndex(entry.xAxisIndex)]
      const own = isValue(y) ? y : isValue(x) ? x : undefined
      const tick = tickUnit(p, own === y ? x : y)
      if (tick) return tick
      if (own) return rawUnits.get(own) ?? own.name ?? ""
    }
    return valueAxisNames.find(Boolean) ?? ""
  }
  const tooltip = option.tooltip as { formatter?: unknown; [key: string]: unknown } | undefined
  if (tooltip && typeof tooltip.formatter !== "function") {
    const template = typeof tooltip.formatter === "string" ? tooltip.formatter : undefined
    const roleOf = (p: TooltipParams) => {
      const role = p.seriesIndex === undefined ? undefined : series[p.seriesIndex]?.role
      return typeof role === "string" ? role : undefined
    }
    // a line or area emphasised by hover reports the hover too, so its row of
    // the axis card can bold (ECharts keeps a line's events off by default)
    for (const entry of series) {
      const focus = (entry.emphasis as { focus?: unknown } | undefined)?.focus
      if (entry.type === "line" && focus === "series") entry.triggerLineEvent = true
    }
    const hover = hoverStateFor(option)
    const itemTriggered = tooltip.trigger === "item"
    tooltip.formatter = tooltipFormatter(template, unitFor, nameFor, noteFor, roleOf, {
      hovered: () => hover.series,
      stacked: (p) => {
        const entry = p.seriesIndex === undefined ? undefined : series[p.seriesIndex]
        return itemTriggered && entry?.type === "bar" && entry.stack !== undefined
      },
    })
  }

  formatVisualMaps(option)
  if (style.theme) {
    applyTheme(option, style.theme)
    applyHouseStyle(option, style.theme)
  }
  attachRenderers(option, style.theme)
  // The value a labelled bar prints (the house style switched the label on), in its axis' tick scale.
  for (const entry of series) {
    const totals = entry.type === "scatter" && entry.role === "total"
    if ((entry.type !== "bar" && !totals) || entry.label?.show !== true || entry.label.formatter !== undefined) continue
    const y = yAxes[axisIndex(entry.yAxisIndex)]
    const x = xAxes[axisIndex(entry.xAxisIndex)]
    const own = isValue(y) ? y : isValue(x) ? x : undefined
    const divisor = (own && scales.get(own)?.divisor) || 1
    // a unit no prefix moves (money) letters its large amounts in words, as its ticks do
    const unit = own ? (rawUnits.get(own) ?? "") : ""
    const words = !(unit && isScalable(unit)) && (own ? (magnitudes.get(own) ?? 0) : 0) >= WORD_TICKS
    if (words) {
      entry.label = {
        ...entry.label,
        formatter:
          entry.role === "step"
            ? (p: { data?: unknown }) => stepLabel(p.data, 1, formatTickWords)
            : (p: { value?: unknown }) => {
                const v = itemNumber(p.value)
                return v === undefined ? "" : formatTickWords(v)
              },
      }
      continue
    }
    if (entry.role === "step") {
      // a step letters its signed change; the totals at either end their amount
      entry.label = { ...entry.label, formatter: (p: { data?: unknown }) => stepLabel(p.data, divisor) }
      continue
    }
    entry.label = {
      ...entry.label,
      formatter: (p: { value?: unknown }) => {
        const v = itemNumber(p.value)
        return v === undefined ? "" : formatCompact(v / divisor)
      },
    }
  }

  // A mark line's label: its name, and on a value y axis its level in the axis' raw unit
  // (`mean 54 EUR/MWh`, `capacity 1.5 GW`); a name set as the whole label keeps its own formatter.
  for (const entry of series) {
    const marks = entry.markLine as { data?: unknown } | undefined
    if (!marks || typeof marks !== "object") continue
    const y = yAxes[axisIndex(entry.yAxisIndex)]
    const unit = isValue(y) ? (rawUnits.get(y) ?? y.name ?? "") : ""
    for (const item of asList<{ name?: unknown; yAxis?: unknown; label?: Record<string, unknown> }>(marks.data)) {
      if (typeof item.name !== "string" || item.label?.formatter !== undefined) continue
      const level = typeof item.yAxis === "number" && isValue(y) ? formatQuantity(item.yAxis, unit) : ""
      const label = [item.name, level].filter(Boolean).join(" ")
      item.label = { ...item.label, formatter: () => label }
    }
  }

  // Light house defaults for a model-authored option that set none.
  if (option.grid === undefined && (option.xAxis !== undefined || option.yAxis !== undefined)) {
    option.grid = { left: 8, right: 24, top: topLegend ? 40 : 24, bottom: 8, containLabel: true }
  }
  const width = layout.width ?? DEFAULT_FIGURE_WIDTH
  fitFewBars(option, width, nameFor)
  fitPlotWidth(option, width)
  fitCredit(option, width)
  fitSankeyLabels(option, width, spec.unit ?? undefined, nameFor)
  fitBandKeys(option, width)
  const legendExtra = layoutBottomLegends(option, nameFor, width)

  return {
    option: option as unknown as EChartsOption,
    height: fitMapHeight(option, width, fitGraphHeight(option, width, spec.height ?? DEFAULT_FIGURE_HEIGHT)) + legendExtra,
    legendHeight: legendExtra,
    maps,
  }
}

/**
 * Probes that the chart can actually respond to a hover, the one interaction
 * every figure needs. Returns null on a healthy chart, the error message
 * otherwise. The caller posts that message back to the session as an event.
 */
export function probeTooltip(chart: ECharts): string | null {
  try {
    chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: 0 })
    chart.dispatchAction({ type: "hideTip" })
    return null
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}
