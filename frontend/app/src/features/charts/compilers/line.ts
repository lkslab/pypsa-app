/** Lines and stacked areas over a time or category x, one series per series value, with an optional secondary axis, reference lines and a time zoom. */
import type { DataZoomComponentOption, LineSeriesOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { mix, parseColor } from "@/lib/registry/colour"
import type { ChartStyle } from "../style"
import {
  type CartesianAxis,
  categoryAxis,
  clampHeight,
  DEFAULT_HEIGHT,
  GRID_LEFT,
  GRID_RIGHT,
  grid,
  niceBounds,
  PANEL_GAP_PX,
  SLIDER_PX,
  TIME_LABELS_PX,
  tiltInset,
  timeAxis,
  UNIT_BAND,
  valueAxis,
} from "./axes"
import { axisScale, formatQuantity } from "../format"
import { houseLegendFor } from "./legend"
import {
  align,
  finiteValues,
  maxMagnitude,
  pairs,
  seriesDimension,
  seriesGroups,
  stackExtent,
  stackMagnitude,
  xDimension,
  xLabels,
  type Encoding,
  type Frame,
} from "./series"
import { applyTheme, FONT, INK, textStyle } from "./theme"
import { tableTooltip } from "./tooltip"
import type { Compiled, CompileOptions, Panel, ReferenceLine, TablePayload } from "./types"

/** A time series past this many points gets the zoom slider and LTTB sampling. */
const ZOOM_ABOVE = 500
/** The px a stacked layout's lower plot takes at the natural height. */
const LOWER_PX = 150
const SLIDER_HEIGHT = 24
const FILLER_ALPHA = 0.25
/** How far toward black a carrier's second and later power areas move, so Charge reads darker than Discharge in both schemes. */
export const REPEAT_SHADE = 0.4
/** How far toward the ink a reference label's text moves from its line colour, for contrast on the surface. */
export const LABEL_INK_MIX = 0.55
/** The gap between the two grids of a stacked layout: room for the upper's last tick label and the lower's axis name. */
const STACKED_GAP_PX = PANEL_GAP_PX + 20
/** Room left of a stacked plot for its tick labels, equal on both so the plots align. */
const STACKED_LEFT = 56
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

export interface LinePanelSpec {
  area: boolean
  /** A category x shared with the other panels of a facet; absent, the frame's own. */
  categories?: string[]
  cols?: number
  /** The px width of the panel's plot, for the category label slots. */
  plotWidth?: number
}

/** A series' colour: a secondary-axis line takes the ink, else its carrier when the spec names one, else its own value on the series dimension. */
function seriesColor(style: ChartStyle, enc: Encoding, name: string, seriesDim: string): string {
  const spec = enc.series_specs?.[name]
  if (spec?.axis === "secondary") return style.theme.ink
  const carrier = spec?.carrier
  return carrier ? style.colorFor(carrier, "carrier") : style.colorFor(name, seriesDim)
}

/** One line (or stacked area) panel: a time x draws `[iso, value]` pairs on a time axis, else values aligned on a category axis. */
export function linePanel(
  frame: Frame,
  enc: Encoding,
  unit: string | null | undefined,
  style: ChartStyle,
  spec: LinePanelSpec,
): Panel {
  const groups = seriesGroups(frame, enc)
  const seriesDim = seriesDimension(enc)
  const categories = enc.time ? [] : (spec.categories ?? xLabels(frame, enc))
  const seen = new Map<string, number>()
  const series = groups.map(({ name, frame: part }): LineSeriesOption => {
    let color = seriesColor(style, enc, name, seriesDim)
    const carrier = enc.series_specs?.[name]?.carrier
    if (spec.area && carrier) {
      // Areas of one spec carrier (Discharge and Charge) step toward black so legend and plot tell them apart.
      const repeats = seen.get(carrier) ?? 0
      seen.set(carrier, repeats + 1)
      if (repeats > 0) color = mix(color, "#000000", REPEAT_SHADE * repeats)
    }
    const item: LineSeriesOption = {
      type: "line",
      name,
      showSymbol: false,
      emphasis: { focus: "series" },
      itemStyle: { color },
      lineStyle: { color },
      data: enc.time ? pairs(part, enc) : align(part, enc, categories),
    }
    if (spec.area) {
      // Samesign: withdrawal stacks below zero instead of cancelling supply.
      item.stack = "total"
      item.stackStrategy = "samesign"
      item.areaStyle = { color, opacity: INK.stackOpacity }
      item.lineStyle = { color: style.theme.surface, width: INK.seam }
    }
    return item
  })
  const base = enc.time
    ? timeAxis(style.theme)
    : categoryAxis(categories, style.theme, {
        horizontal: false,
        cols: spec.cols,
        plotWidth: spec.plotWidth,
        label: (id) => style.nameFor(id, xDimension(enc)),
      })
  // Negative values must not drag the spine and ticks to zero mid-plot: keep them at the plot edge with the labels.
  const xAxis = { ...base, axisLine: { ...base.axisLine, onZero: false } }
  return {
    xAxis,
    yAxis: valueAxis(
      axisScale(spec.area ? stackMagnitude(frame, enc) : maxMagnitude(frame), unit),
      style.theme,
    ),
    series,
    legend: enc.series ? groups.map((group) => group.name) : [],
  }
}

const isSecondary = (enc: Encoding, name: string): boolean =>
  enc.series_specs?.[name]?.axis === "secondary"

/** `color` at `alpha` as the rgba string ECharts reads. */
function withAlpha(color: string, alpha: number): string {
  const rgb = parseColor(color)
  if (!rgb) throw new Error(`not a solid colour: ${color}`)
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha})`
}

/** The slider and the inside zoom over every x axis, the slider sitting above the legend. */
function timeZoom(theme: ChartTheme, axes: number[], bottom: number): DataZoomComponentOption[] {
  return [
    {
      type: "slider",
      xAxisIndex: axes,
      bottom: bottom + (SLIDER_PX - SLIDER_HEIGHT) / 2,
      height: SLIDER_HEIGHT,
      borderColor: theme.steelLight,
      fillerColor: withAlpha(theme.steel, FILLER_ALPHA),
      backgroundColor: "transparent",
      showDataShadow: false,
      brushSelect: false,
      handleStyle: { color: theme.surface, borderColor: theme.steel },
      moveHandleStyle: { color: theme.steel },
      textStyle: textStyle(theme, FONT.amount, theme.muted),
      labelFormatter: (value: number | string) => {
        const date = new Date(value)
        return `${date.getDate()} ${MONTHS[date.getMonth()]}`
      },
    },
    { type: "inside", xAxisIndex: axes },
  ]
}

/** `axis` widened to a nice range that holds zero, the data and every reference value. */
function widened(axis: CartesianAxis, low: number, high: number, values: number[]): CartesianAxis {
  if (values.length === 0) return axis
  const bounds = niceBounds(Math.min(low, ...values), Math.max(high, ...values))
  return { ...axis, ...bounds }
}

/** The extent of a panel's data, zero included, areas by their samesign stacks. */
function extent(frame: Frame, enc: Encoding, area: boolean): [number, number] {
  if (area) {
    const { up, down } = stackExtent(frame, enc)
    return [-down, up]
  }
  const values = finiteValues(frame)
  return [Math.min(0, ...values), Math.max(0, ...values)]
}

/** A dashed reference line with its label over a surface halo. */
function referenceMark(value: number, text: string, color: string, theme: ChartTheme) {
  return {
    yAxis: value,
    lineStyle: { color, width: INK.edge, type: "dashed" as const },
    label: {
      show: true,
      formatter: text,
      position: "insideEndTop" as const,
      ...textStyle(theme, FONT.text, mix(color, theme.ink, LABEL_INK_MIX)),
      textBorderColor: theme.surface,
      textBorderWidth: INK.halo,
    },
  }
}

/**
 * Draws the numeric reference lines of one axis as mark lines on that axis' series: on the line's own series
 * when it names one there, else the axis' first. `"mean"` lines are the duration marks' business.
 */
function applyReferenceLines(
  series: LineSeriesOption[],
  lines: ReferenceLine[],
  unit: string | null | undefined,
  enc: Encoding,
  style: ChartStyle,
): void {
  if (series.length === 0) return
  const seriesDim = seriesDimension(enc)
  const marks = new Map<LineSeriesOption, ReturnType<typeof referenceMark>[]>()
  for (const line of lines) {
    if (typeof line.value !== "number") continue
    const target = series.find((entry) => entry.name === line.series) ?? series[0]
    const color = line.series ? seriesColor(style, enc, line.series, seriesDim) : style.theme.muted
    const mark = referenceMark(
      line.value,
      line.label ?? formatQuantity(line.value, unit),
      color,
      style.theme,
    )
    marks.set(target, [...(marks.get(target) ?? []), mark])
  }
  for (const [entry, data] of marks)
    entry.markLine = { symbol: "none", silent: true, animation: false, data }
}

export function compileLine(
  payload: TablePayload,
  options: CompileOptions,
  spec: { area?: boolean } = {},
): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { style, width } = options
  const { theme } = style
  const area = spec.area ?? payload.definition.form === "area"
  const plotWidth = width - GRID_LEFT - GRID_RIGHT
  const categories = enc.time ? [] : xLabels(data, enc)

  // Series on the secondary axis split off into their own panel; the rest keep the primary one.
  const seriesColumn = enc.series ? data.columns.indexOf(enc.series) : -1
  const onSecondary = (row: Frame["rows"][number]) =>
    seriesColumn >= 0 && isSecondary(enc, String(row[seriesColumn] ?? ""))
  const primaryFrame: Frame = {
    columns: data.columns,
    rows: data.rows.filter((r) => !onSecondary(r)),
  }
  const secondaryFrame: Frame = { columns: data.columns, rows: data.rows.filter(onSecondary) }
  const hasSecondary = secondaryFrame.rows.length > 0
  const stacked = hasSecondary && enc.layout === "stacked"

  const panel = linePanel(primaryFrame, enc, unit, style, { area, categories, plotWidth })
  const lower = hasSecondary
    ? linePanel(secondaryFrame, enc, unit, style, { area: false, categories, plotWidth })
    : undefined
  const secondaryUnit = lower ? (enc.series_specs?.[lower.legend[0]]?.unit ?? unit) : undefined
  const refs = enc.reference_lines ?? []
  const numeric = (axis: ReferenceLine["axis"]) =>
    refs.filter((line) => line.axis === axis && typeof line.value === "number")
  const values = (lines: ReferenceLine[]) => lines.map((line) => Number(line.value))

  const lineSeries = (entries: Panel["series"]) =>
    entries.filter((entry): entry is LineSeriesOption => entry.type === "line")
  const upper = lineSeries(panel.series)
  const lowerSeries = lineSeries(lower?.series ?? [])
  applyReferenceLines(upper, numeric("primary"), unit, enc, style)
  applyReferenceLines(lowerSeries, numeric("secondary"), secondaryUnit, enc, style)

  const yPrimary = widened(
    panel.yAxis,
    ...extent(primaryFrame, enc, area),
    values(numeric("primary")),
  )
  const ySecondary = lower
    ? widened(
        valueAxis(axisScale(maxMagnitude(secondaryFrame), secondaryUnit), theme),
        ...extent(secondaryFrame, enc, false),
        values(numeric("secondary")),
      )
    : undefined

  const all = [...upper, ...lowerSeries]
  const longest = Math.max(0, ...seriesGroups(data, enc).map((group) => group.frame.rows.length))
  const zoomed = Boolean(enc.time) && longest > ZOOM_ABOVE
  if (zoomed) for (const entry of all) entry.sampling = "lttb"

  const legend = houseLegendFor(
    { ...panel, legend: enc.series ? seriesGroups(data, enc).map((group) => group.name) : [] },
    enc,
    style,
    width,
  )
  const zoomBand = zoomed ? SLIDER_PX : 0
  const natural = stacked ? clampHeight(DEFAULT_HEIGHT + LOWER_PX + STACKED_GAP_PX) : DEFAULT_HEIGHT
  const height = options.height ?? natural + legend.height + zoomBand
  const base = grid({
    horizontal: false,
    legendHeight: legend.height,
    leftInset: enc.time ? 0 : tiltInset(categories, plotWidth),
  })

  let layout: Record<string, unknown>
  if (stacked && ySecondary) {
    const plots = (naturalPx: number) => naturalPx - UNIT_BAND - STACKED_GAP_PX - TIME_LABELS_PX
    const avail = height - legend.height - zoomBand - UNIT_BAND - STACKED_GAP_PX - TIME_LABELS_PX
    const lowerPx = Math.round((avail * LOWER_PX) / plots(natural))
    const upperPx = avail - lowerPx
    const plot = { left: STACKED_LEFT, right: GRID_RIGHT, containLabel: false }
    const xHidden = { ...panel.xAxis, gridIndex: 0 }
    xHidden.axisLabel = { ...xHidden.axisLabel, show: false }
    // The lower grid carries the shared x axis: the upper's spine is a muted hairline at every width.
    xHidden.axisLine = { ...xHidden.axisLine, lineStyle: { color: theme.steel, width: INK.seam } }
    lowerSeries.forEach((entry) => Object.assign(entry, { xAxisIndex: 1, yAxisIndex: 1 }))
    layout = {
      grid: [
        { ...plot, top: UNIT_BAND, height: upperPx },
        { ...plot, top: UNIT_BAND + upperPx + STACKED_GAP_PX, height: lowerPx },
      ],
      xAxis: [xHidden, { ...panel.xAxis, gridIndex: 1 }],
      yAxis: [yPrimary, { ...ySecondary, gridIndex: 1 }],
      axisPointer: { link: [{ xAxisIndex: "all" }] },
    }
  } else {
    const right = ySecondary && {
      ...ySecondary,
      position: "right" as const,
      splitLine: { show: false },
      nameTextStyle: { ...ySecondary.nameTextStyle, align: "right" as const },
    }
    lowerSeries.forEach((entry) => Object.assign(entry, { xAxisIndex: 0, yAxisIndex: 1 }))
    layout = {
      grid: { ...base, bottom: Number(base.bottom) + zoomBand },
      xAxis: panel.xAxis,
      yAxis: right ? [yPrimary, right] : yPrimary,
    }
  }

  const unitOf = (p: { seriesName?: string }) =>
    enc.series_specs?.[p.seriesName ?? ""]?.unit ?? unit
  const hasUnits = Object.values(enc.series_specs ?? {}).some((entry) => entry.unit)
  const option = applyTheme(
    {
      ...layout,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(enc, style, hasUnits ? unitOf : unit, "cross"),
      ...(zoomed && {
        dataZoom: timeZoom(theme, stacked ? [0, 1] : [0], legend.height),
      }),
      series: [...upper, ...lowerSeries],
    },
    theme,
  )
  return { option, height }
}
