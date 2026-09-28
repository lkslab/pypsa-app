/**
 * Binds an assistant-authored figure.json (option plus data kept beside it,
 * never inline) into a concrete ECharts option. The stored option is the
 * agent's words: series names and category values are carrier ids. This is
 * the one place that turns a dataset id into rows, a carrier id into its
 * colour, and an id into the display name the reader sees (legend, axis,
 * tooltip, labels) without renaming anything in the option, so the id keeps
 * driving the colour binding. Plain module, no React or DOM, so the headless
 * gallery renderer imports it as-is.
 */
import type { ECharts, EChartsOption } from "echarts"
import { DEFAULT_FIGURE_WIDTH, isBottomLegend, layoutBottomLegends, type LegendBox } from "./legend-layout.ts"

export interface FigureSpec {
  version: 1
  option: Record<string, unknown>
  datasets: Record<string, { columns: string[]; rows: unknown[][] }>
  /** The chart slot height in px the figure asks the card for. */
  height?: number
  /** GeoJSON FeatureCollections the option's geo component and map series name. */
  maps?: Record<string, unknown>
}

export interface FigureStyle {
  colorFor: (name: string) => string | undefined
  nameFor: (name: string) => string
}

export interface FigureLayout {
  /** The chart's width in px, what the legend rows are counted against. */
  width?: number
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

interface StyledItem {
  name?: string
  itemStyle?: { color?: unknown; [key: string]: unknown }
  /** A treemap sector's carriers. */
  children?: unknown
  [key: string]: unknown
}

interface SeriesEntry extends StyledItem {
  type?: string
  color?: unknown
  colorBy?: string
  lineStyle?: { color?: unknown; [key: string]: unknown }
  areaStyle?: { color?: unknown; [key: string]: unknown }
  label?: { formatter?: unknown; [key: string]: unknown }
  upperLabel?: { formatter?: unknown; [key: string]: unknown }
  data?: unknown
  links?: unknown
  map?: string
  datasetId?: unknown
  encode?: unknown
  xAxisIndex?: unknown
  yAxisIndex?: unknown
}

/** A graph edge; the conversion graph names the bus carrier each one touches. */
interface GraphLink {
  carrier?: unknown
  lineStyle?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

interface AxisEntry {
  type?: string
  name?: string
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
 * Colours each named data item (pie slices, sankey nodes, per-carrier bars,
 * treemap leaves) that has none of its own. A treemap sector's `children`
 * are visited even when the sector header carries a colour of its own.
 */
function colourItems(items: unknown, colorFor: FigureStyle["colorFor"]) {
  for (const item of asList<StyledItem>(items)) {
    if (!item || typeof item !== "object") continue
    if (item.children !== undefined) colourItems(item.children, colorFor)
    if (!item.name || item.itemStyle?.color !== undefined) continue
    const color = colorFor(item.name)
    if (color) item.itemStyle = { ...item.itemStyle, color }
  }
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
  const bound = spec.datasets[datasetId]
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

/** A short stable name for a map's content, so identical maps share one ECharts registration. */
/**
 * ECharts wraps a label only at spaces, so a hyphenated word wider than the
 * label's width breaks mid-word ("Combined-C / ycle Gas"). Put a line break
 * after each hyphen of a word that would not fit; short names stay whole.
 * The width estimate is the usual sans-serif average of 0.55 em per glyph.
 */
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

/**
 * The numbers of one point: the encoded value dimensions of a dataset row, or
 * the value itself. Under an axis-triggered tooltip the header already carries
 * the axis value, so a point on a numeric x axis (a year, a share of hours)
 * shows its y alone.
 */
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
  const dims = p.encode?.x ?? p.encode?.y ?? []
  if (Array.isArray(value) && dims.length) {
    const named = value[dims[0]]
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

/**
 * Renders a tooltip the way ECharts' default does (a header, one marker
 * line per series), but with display names for every id and the value
 * axis unit beside the number, so ids never reach the reader. Under an axis
 * trigger a line names its series alone: the item name is the axis value the
 * header already shows (a timestamp, a category). A template the figure
 * carried ("{b}: {c} TWh ({d}%)") is honoured with the same substitutions,
 * since it names the unit the client cannot know.
 */
function tooltipFormatter(
  template: string | undefined,
  unitFor: (p: TooltipParams) => string,
  nameFor: FigureStyle["nameFor"],
  noteFor: (value: string) => string = () => "",
) {
  const muted = (text: string) => `<span style="opacity:.65;font-size:.9em">${escapeHtml(text)}</span>`
  const fill = (p: TooltipParams, axisTriggered = false) => {
    const values = pointValues(p, axisTriggered)
    const number = values.map(formatNumber).join(" / ")
    const series = escapeHtml(nameFor(p.seriesName ?? ""))
    const name = escapeHtml(nameFor(itemName(p)))
    if (template) {
      return template
        .replace(/\{a\}/g, series)
        .replace(/\{b\}/g, name)
        .replace(/\{c\}/g, number)
        .replace(/\{d\}/g, p.percent == null ? "" : formatNumber(p.percent))
        .replace(/\n/g, "<br/>")
    }
    const unit = unitFor(p)
    const amount = `<b>${number}</b>${unit ? ` ${escapeHtml(unit)}` : ""}`
    const detail = itemDetail(p)
    const tail = detail ? `<br/>${muted(detail)}` : ""
    if (p.percent != null) return `${p.marker ?? ""}${name} ${amount} (${formatNumber(p.percent)}%)${tail}`
    const label = !axisTriggered && series && name && series !== name ? `${series} · ${name}` : series || name
    return `${p.marker ?? ""}${label ? `${label} ` : ""}${amount}${tail}`
  }
  return (params: TooltipParams | TooltipParams[]) => {
    if (!Array.isArray(params)) return fill(params)
    if (!params.length) return ""
    const first = params[0]
    const raw = first.axisValueLabel ?? ""
    // ECharts reports the axis as "xAxis.category" / "yAxis.category".
    const category = first.axisType?.includes("category") ?? false
    const note = category ? noteFor(raw) : ""
    const header = category ? escapeHtml(nameFor(raw)) : escapeHtml(raw)
    return [note ? `${header} ${muted(`for ${note}`)}` : header, ...params.map((p) => fill(p, true))]
      .filter(Boolean)
      .join("<br/>")
  }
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
    if (!series.name) continue
    const hasOwnColor =
      series.color !== undefined ||
      series.itemStyle?.color !== undefined ||
      series.lineStyle?.color !== undefined ||
      series.areaStyle?.color !== undefined
    if (hasOwnColor) continue
    const color = colorFor(series.name)
    if (!color) continue
    series.itemStyle = { ...series.itemStyle, color }
  }
}

/**
 * Deep-copies the option, fills every `dataset[i]` that has an `id` and no
 * `source` from `datasets[id]`, colours every series (and named data item)
 * that carries no colour of its own, installs display-name formatters (the
 * legend, category axes, and the labels of pies, sankeys and treemaps),
 * renames the maps to content hashes for a shared ECharts registration and
 * lays the bottom legend out for `layout.width` (the chat column's when
 * unknown), growing the height by the rows it needs.
 */
export function bindFigure(spec: FigureSpec, style: FigureStyle, layout: FigureLayout = {}): BoundFigure {
  const option = structuredClone(spec.option)
  const { colorFor, nameFor } = style

  for (const dataset of asList<DatasetEntry>(option.dataset)) {
    if (!dataset.id || dataset.source !== undefined) continue
    const bound = spec.datasets[dataset.id]
    if (!bound) throw new Error(`figure references unknown dataset "${dataset.id}"`)
    // Intentionally aliases `bound`'s rows/columns arrays rather than deep-
    // cloning them: `option` itself is a fresh structuredClone above, so
    // sharing the underlying row data with `spec.datasets` is safe (nothing
    // here mutates a row or column in place) and skips copying a dataset
    // that can be the bulk of a figure's payload.
    dataset.source = [bound.columns, ...bound.rows]
  }

  // Maps: ECharts keeps registrations for the page's lifetime with no way to
  // drop one, so the name is the content's hash and identical maps share it.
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
  for (const entry of series) {
    if (entry.type === "map" && entry.map && renamed.has(entry.map)) entry.map = renamed.get(entry.map)
    if (entry.type === "pie") materialisePie(entry, spec)
    const perItem = entry.type === "pie" || entry.type === "sankey" || entry.colorBy === "data"
    if (perItem) {
      colourItems(entry.data, colorFor)
    } else if (entry.name && !hasOwnColor(entry)) {
      const color = colorFor(entry.name)
      if (color) {
        entry.itemStyle = { ...entry.itemStyle, color }
        if (entry.type === "line") {
          entry.lineStyle = { ...entry.lineStyle, color }
          if (entry.areaStyle) entry.areaStyle = { ...entry.areaStyle, color }
        }
      }
    }
    if (entry.type === "graph") {
      // Conversion graph: nodes are filled by sector server-side; every
      // edge names the bus carrier it touches and takes that carrier's colour.
      for (const link of asList<GraphLink>(entry.links)) {
        if (typeof link.carrier !== "string" || link.lineStyle?.color !== undefined) continue
        const color = colorFor(link.carrier)
        if (color) link.lineStyle = { ...link.lineStyle, color }
      }
    }
    const named = entry.type === "pie" || entry.type === "sankey" || entry.type === "treemap"
    if (named && entry.label?.formatter === undefined) {
      entry.label = { ...entry.label, formatter: (p: { name?: string }) => nameFor(p.name ?? "") }
    }
    if (entry.type === "treemap" && entry.upperLabel?.formatter === undefined) {
      entry.upperLabel = { ...entry.upperLabel, formatter: (p: { name?: string }) => nameFor(p.name ?? "") }
    }
  }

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
  for (const axis of axes) {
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

  // The unit of a point is the name of the value axis its series reads: its
  // y axis, or its x axis when the y is categorical (horizontal bars). A
  // point that names no series falls back to the first named value axis, y
  // axes first so a named numeric x axis (a share of hours) is never taken
  // for the unit.
  const xAxes = asList<AxisEntry>(option.xAxis)
  const yAxes = asList<AxisEntry>(option.yAxis)
  const isValue = (a: AxisEntry | undefined) => a !== undefined && (a.type === "value" || a.type === "log")
  const valueAxisNames = [...yAxes, ...xAxes].filter(isValue).map((a) => a.name ?? "")
  const axisIndex = (v: unknown) => (typeof v === "number" ? v : 0)
  // A tick's own unit wins over its value axis name: the category is the
  // axis-triggered header, or the point's own category value.
  const tickUnit = (p: TooltipParams, category: AxisEntry | undefined) => {
    const units = category && unitsOf.get(category)
    if (!units?.size) return undefined
    const raw = p.axisValueLabel ?? (Array.isArray(p.value) ? p.value[0] : p.name)
    return units.get(String(raw ?? ""))
  }
  const unitFor = (p: TooltipParams) => {
    if (p.seriesType === "pie" || p.seriesType === "sankey") return ""
    const entry = p.seriesIndex === undefined ? undefined : series[p.seriesIndex]
    if (entry) {
      const y = yAxes[axisIndex(entry.yAxisIndex)]
      const x = xAxes[axisIndex(entry.xAxisIndex)]
      const own = isValue(y) ? y : isValue(x) ? x : undefined
      const tick = tickUnit(p, own === y ? x : y)
      if (tick) return tick
      if (own) return own.name ?? ""
    }
    return valueAxisNames.find(Boolean) ?? ""
  }
  const tooltip = option.tooltip as { formatter?: unknown; [key: string]: unknown } | undefined
  if (tooltip && typeof tooltip.formatter !== "function") {
    const template = typeof tooltip.formatter === "string" ? tooltip.formatter : undefined
    tooltip.formatter = tooltipFormatter(template, unitFor, nameFor, noteFor)
  }

  // Light house defaults for a model-authored option that set none.
  if (option.grid === undefined && (option.xAxis !== undefined || option.yAxis !== undefined)) {
    option.grid = { left: 8, right: 24, top: topLegend ? 40 : 24, bottom: 8, containLabel: true }
  }
  const legendExtra = layoutBottomLegends(option, nameFor, layout.width ?? DEFAULT_FIGURE_WIDTH)

  return {
    option: option as unknown as EChartsOption,
    height: (spec.height ?? DEFAULT_FIGURE_HEIGHT) + legendExtra,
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
