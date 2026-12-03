/** Lines and stacked areas over a time or category x, one series per series value, with an optional secondary axis, reference lines and a time zoom. */
import type { DataZoomComponentOption, LineSeriesOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { mix, parseColor } from "@/lib/registry/colour"
import type { ChartPalette } from "../palette"
import {
  categoryAxis,
  clampHeight,
  DEFAULT_HEIGHT,
  GRID_LEFT,
  GRID_RIGHT,
  grid,
  PANEL_GAP_PX,
  SLIDER_PX,
  TIME_LABELS_PX,
  tiltInset,
  timeAxis,
  UNIT_BAND,
  valueAxis,
  widened,
} from "./axes"
import { axisScale } from "../format"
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
import { applyReferenceLines, isValueLine, seriesColor } from "./reference-lines"
import { tableTooltip } from "./tooltip"

import type { Compiled, CompileOptions, Panel, ReferenceLine, TablePayload } from "./types"

/** The `id` the secondary y axis carries, so the style pass can tell it from the primary. */
export const SECONDARY_AXIS = "secondary"

/** A time series past this many points gets the zoom slider and LTTB sampling. */
const ZOOM_ABOVE = 500
/** The px a stacked layout's lower plot takes at the natural height. */
const LOWER_PX = 150
const SLIDER_HEIGHT = 24
const FILLER_ALPHA = 0.25
/** How far toward black a carrier's second and later power areas move, so Charge reads darker than Discharge in both schemes. */
export const REPEAT_SHADE = 0.4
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

/** One line (or stacked area) panel: a time x draws `[iso, value]` pairs on a time axis, else values aligned on a category axis. */
export function linePanel(
  frame: Frame,
  enc: Encoding,
  unit: string | null | undefined,
  palette: ChartPalette,
  spec: LinePanelSpec,
): Panel {
  const groups = seriesGroups(frame, enc)
  const seriesDim = seriesDimension(enc)
  const categories = enc.time ? [] : (spec.categories ?? xLabels(frame, enc))
  const seen = new Map<string, number>()
  const series = groups.map(({ name, frame: part }): LineSeriesOption => {
    let color = seriesColor(palette, enc, name, seriesDim)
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
      item.lineStyle = { color: palette.theme.surface, width: INK.seam }
    }
    return item
  })
  const base = enc.time
    ? timeAxis(palette.theme)
    : categoryAxis(categories, palette.theme, {
        horizontal: false,
        cols: spec.cols,
        plotWidth: spec.plotWidth,
        label: (id) => palette.nameFor(id, xDimension(enc)),
      })
  // Negative values must not drag the spine and ticks to zero mid-plot: keep them at the plot edge with the labels.
  const xAxis = { ...base, axisLine: { ...base.axisLine, onZero: false } }
  return {
    xAxis,
    yAxis: valueAxis(
      axisScale(spec.area ? stackMagnitude(frame, enc) : maxMagnitude(frame), unit),
      palette.theme,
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

/** The extent of a panel's data, zero included, areas by their samesign stacks. */
function extent(frame: Frame, enc: Encoding, area: boolean): [number, number] {
  if (area) {
    const { up, down } = stackExtent(frame, enc)
    return [-down, up]
  }
  const values = finiteValues(frame)
  return [Math.min(0, ...values), Math.max(0, ...values)]
}

export function compileLine(
  payload: TablePayload,
  options: CompileOptions,
  spec: { area?: boolean } = {},
): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { palette, width } = options
  const { theme } = palette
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
  const secondaryFrame: Frame = {
    columns: data.columns,
    rows: data.rows.filter(onSecondary),
  }
  const hasSecondary = secondaryFrame.rows.length > 0
  const stacked = hasSecondary && enc.layout === "stacked"

  const panel = linePanel(primaryFrame, enc, unit, palette, {
    area,
    categories,
    plotWidth,
  })
  const lower = hasSecondary
    ? linePanel(secondaryFrame, enc, unit, palette, {
        area: false,
        categories,
        plotWidth,
      })
    : undefined
  const secondaryUnit = lower ? (enc.series_specs?.[lower.legend[0]]?.unit ?? unit) : undefined
  const refs = enc.reference_lines ?? []
  const onAxis = (axis: ReferenceLine["axis"]) => refs.filter((line) => line.axis === axis)
  const values = (lines: ReferenceLine[]) =>
    lines.filter(isValueLine).map((line) => Number(line.value))

  const lineSeries = (entries: Panel["series"]) =>
    entries.filter((entry): entry is LineSeriesOption => entry.type === "line")
  const upper = lineSeries(panel.series)
  const lowerSeries = lineSeries(lower?.series ?? [])
  applyReferenceLines(upper, onAxis("primary"), unit, enc, palette)
  applyReferenceLines(lowerSeries, onAxis("secondary"), secondaryUnit, enc, palette)

  const yPrimary = widened(
    panel.yAxis,
    ...extent(primaryFrame, enc, area),
    values(onAxis("primary")),
  )
  const ySecondary = lower
    ? {
        ...widened(
          valueAxis(axisScale(maxMagnitude(secondaryFrame), secondaryUnit), theme),
          ...extent(secondaryFrame, enc, false),
          values(onAxis("secondary")),
        ),
        id: SECONDARY_AXIS,
      }
    : undefined

  const all = [...upper, ...lowerSeries]
  const longest = Math.max(0, ...seriesGroups(data, enc).map((group) => group.frame.rows.length))
  const zoomed = Boolean(enc.time) && longest > ZOOM_ABOVE
  if (zoomed) for (const entry of all) entry.sampling = "lttb"

  const legend = houseLegendFor(
    {
      ...panel,
      legend: enc.series ? seriesGroups(data, enc).map((group) => group.name) : [],
    },
    enc,
    palette,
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
    xHidden.axisLine = {
      ...xHidden.axisLine,
      lineStyle: { color: theme.steel, width: INK.seam },
    }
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
      tooltip: tableTooltip(enc, palette, hasUnits ? unitOf : unit, "cross"),
      ...(zoomed && {
        dataZoom: timeZoom(theme, stacked ? [0, 1] : [0], legend.height),
      }),
      series: [...upper, ...lowerSeries],
    },
    theme,
  )
  return { option, height }
}
