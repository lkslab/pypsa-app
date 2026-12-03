/** Bars: one bar per x category, one series per series value; many or long categories flip the chart horizontal. */
import type { BarSeriesOption, ScatterSeriesOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { isCarrierDimension, type ChartPalette } from "../palette"
import {
  BAR_MAX_WIDTH,
  categoryAxis,
  clampHeight,
  DEFAULT_HEIGHT,
  goesHorizontal,
  GRID_LEFT,
  GRID_RIGHT,
  grid,
  tiltInset,
  valueAxis,
  widened,
} from "./axes"
import { axisScale, type AxisScale } from "../format"
import { quantityLabel, scaleLabel } from "./labels"
import { applyReferenceLines, isValueLine } from "./reference-lines"
import { houseLegendFor } from "./legend"
import {
  align,
  finiteValues,
  maxMagnitude,
  partition,
  seriesDimension,
  seriesGroups,
  stackExtent,
  stackMagnitude,
  xDimension,
  xLabels,
  type Encoding,
  type Frame,
} from "./series"
import { applyTheme, FONT, groundStrip, INK, textStyle } from "./theme"
import { referenceTooltip, tableTooltip } from "./tooltip"
import type { Compiled, CompileOptions, Panel, TablePayload } from "./types"

export interface BarLayout {
  categories: string[]
  horizontal: boolean
}

/** The category order and orientation the bars draw with, shared across facet panels. */
export function barLayout(
  frame: Frame,
  enc: Encoding,
  nameFor: ChartPalette["nameFor"],
  keepOrder = false,
): BarLayout {
  const categories = xLabels(frame, enc)
  const dimension = xDimension(enc)
  const horizontal = goesHorizontal(
    categories.map((category) => nameFor(category, dimension)),
    enc.time,
  )
  if (!horizontal || keepOrder) return { categories, horizontal }
  const parts = enc.facet ? partition(frame, enc.facet).map((part) => part.frame) : [frame]
  const totals = categories.map(() => 0)
  for (const part of parts) {
    const aligned = seriesGroups(part, enc).map((group) => align(group.frame, enc, categories))
    categories.forEach((_, i) => {
      totals[i] += Math.abs(aligned.reduce((sum, values) => sum + (values[i] ?? 0), 0))
    })
  }
  const order = categories.map((_, i) => i).sort((a, b) => totals[b] - totals[a])
  return { categories: order.map((i) => categories[i]), horizontal }
}

export interface BarPanelSpec {
  stacked: boolean
  layout: BarLayout
  /** Facet columns, for the category label slots. */
  cols?: number
  /** The px width of the panel's plot, for the category label slots. */
  plotWidth?: number
  /** Whether the whole table holds one series, so the panel labels its bars; defaults to this panel's own series count. */
  lone?: boolean
  /** The scale the value labels divide by, read when a label draws; defaults to the panel's own axis scale. */
  labelScale?: () => AxisScale
  /** Compare stacks: `net` adds a net-total marker per x, `share` caps the value axis at 100. */
  totals?: Totals
}

/** A bar panel and the net-total markers that draw over it. */
export interface BarPanel extends Panel {
  markers: ScatterSeriesOption[]
}

export interface Totals {
  net: boolean
  share: boolean
}

/** The most x values whose net total is lettered. */
const MAX_LETTERED = 10
const NET = "Net"
/** The px a diamond's label keeps from the edge of the widest bar. */
const CLEAR = 4

/** One marker per x at its net total, a diamond only where negatives pull the stack below its sum, else transparent so its label stays. */
function netMarker(
  groups: { frame: Frame }[],
  enc: Encoding,
  categories: string[],
  horizontal: boolean,
  unit: string | null | undefined,
  theme: ChartTheme,
): ScatterSeriesOption {
  const aligned = groups.map((group) => align(group.frame, enc, categories))
  const data = categories.flatMap((category, i) => {
    const present = aligned.map((values) => values[i]).filter((v): v is number => v !== null)
    if (present.length === 0) return []
    const net = present.reduce((sum, v) => sum + v, 0)
    const diamond = present.some((v) => v < 0)
    return [
      {
        name: category,
        value: [category, net],
        symbol: diamond ? "diamond" : "circle",
        symbolSize: diamond ? 10 : 1,
        itemStyle: diamond
          ? {
              color: theme.ink,
              borderColor: theme.surface,
              borderWidth: INK.mark,
            }
          : { color: "transparent" },
        // A diamond sits inside the stack, so its label steps clear of the bar beside it.
        ...(diamond && {
          label: {
            position: horizontal ? ("top" as const) : ("right" as const),
            distance: BAR_MAX_WIDTH / 2 + CLEAR,
          },
        }),
      },
    ]
  })
  return {
    type: "scatter",
    name: NET,
    z: 5,
    encode: horizontal ? { x: 1, y: 0 } : { x: 0, y: 1 },
    data,
    label: {
      show: categories.length <= MAX_LETTERED,
      ...textStyle(theme, FONT.amount, theme.ink),
      position: horizontal ? "right" : "top",
      formatter: quantityLabel<{ value?: unknown }>(unit, (p) =>
        Array.isArray(p.value) && typeof p.value[1] === "number" ? p.value[1] : undefined,
      ),
    },
    labelLayout: { hideOverlap: true },
  }
}

/** A muted value label past the bar end, inside the end for a negative bar; hidden where labels would overprint. */
function valueLabels(
  item: BarSeriesOption,
  horizontal: boolean,
  scale: () => AxisScale,
  theme: ChartTheme,
): void {
  const label = (position: "right" | "top" | "insideLeft" | "insideBottom") => ({
    show: true,
    ...textStyle(theme, FONT.amount, theme.muted),
    position,
    formatter: scaleLabel<{ value?: unknown }>(scale, (p) =>
      typeof p.value === "number" ? p.value : undefined,
    ),
  })
  const outward = horizontal ? "right" : "top"
  const inward = horizontal ? "insideLeft" : "insideBottom"
  item.label = label(outward)
  item.labelLayout = { hideOverlap: true }
  item.data = (item.data ?? []).map((entry) => {
    const value =
      entry !== null && typeof entry === "object" && "value" in entry ? entry.value : entry
    if (typeof value !== "number" || value >= 0) return entry
    const base = entry !== null && typeof entry === "object" && "value" in entry ? entry : { value }
    return { ...base, label: label(inward) }
  })
}

/** One bar panel over `enc.x`, a series per `enc.series` value. */
export function barPanel(
  frame: Frame,
  enc: Encoding,
  unit: string | null | undefined,
  palette: ChartPalette,
  spec: BarPanelSpec,
): BarPanel {
  const { categories, horizontal } = spec.layout
  const groups = seriesGroups(frame, enc)
  const x = xDimension(enc)
  const seriesDim = seriesDimension(enc)
  const theme = palette.theme
  const scale = axisScale(spec.stacked ? stackMagnitude(frame, enc) : maxMagnitude(frame), unit)
  const lone = !spec.stacked && (spec.lone ?? groups.length === 1)
  const border = spec.stacked
    ? { borderColor: theme.surface, borderWidth: INK.seam, borderRadius: 0 }
    : {
        borderColor: theme.ink,
        borderWidth: INK.edge,
        borderRadius: INK.radius,
      }
  const series = groups.map(({ name, frame: part }, index): BarSeriesOption => {
    const values = align(part, enc, categories)
    const item: BarSeriesOption = {
      type: "bar",
      name,
      barMaxWidth: BAR_MAX_WIDTH,
      emphasis: { focus: "series" },
    }
    if (enc.series) {
      item.itemStyle = { ...border, color: palette.colorFor(name, seriesDim) }
      item.data = values
    } else if (isCarrierDimension(x)) {
      item.colorBy = "data"
      item.itemStyle = border
      item.data = categories.map((category, i) => ({
        name: category,
        value: values[i],
        itemStyle: { color: palette.colorFor(category, x) },
      }))
    } else {
      // One series, and the category is no carrier: colour would encode nothing, so one hue.
      item.itemStyle = { ...border, color: palette.colorFor(name, seriesDim) }
      item.data = values
    }
    if (spec.stacked) {
      item.stack = "total"
      item.stackStrategy = "samesign"
    }
    if (lone) valueLabels(item, horizontal, spec.labelScale ?? (() => scale), theme)
    if (index === 0) item.markLine = groundStrip(theme, horizontal)
    return item
  })
  const totals = spec.totals
  const markers =
    totals && totals.net && !totals.share
      ? [netMarker(groups, enc, categories, horizontal, unit, theme)]
      : []
  const category = {
    ...categoryAxis(categories, theme, {
      horizontal,
      cols: spec.cols,
      plotWidth: spec.plotWidth,
      label: (id) => palette.nameFor(id, x),
    }),
    // The ground strip stands in for the spine.
    axisLine: { show: false },
  }
  const value = {
    ...valueAxis(scale, theme, { horizontal }),
    ...(totals?.share && { max: 100 }),
  }
  return {
    xAxis: horizontal ? value : category,
    yAxis: horizontal ? category : value,
    series,
    markers,
    legend: enc.series ? groups.map((group) => group.name) : [],
  }
}

/** The natural height: a fixed slot for vertical bars, one that grows per category (and per series, unstacked) for horizontal ones. */
export function barHeight(layout: BarLayout, seriesCount: number, stacked: boolean): number {
  if (!layout.horizontal) return DEFAULT_HEIGHT
  return clampHeight(80 + layout.categories.length * (10 + 9 * (stacked ? 1 : seriesCount)))
}

/** The extent the bars draw, zero included, stacks by their samesign sums. */
function barExtent(frame: Frame, enc: Encoding, stacked: boolean): [number, number] {
  if (stacked) {
    const { up, down } = stackExtent(frame, enc)
    return [-down, up]
  }
  const values = finiteValues(frame)
  return [Math.min(0, ...values), Math.max(0, ...values)]
}

export function compileBar(
  payload: TablePayload,
  options: CompileOptions,
  totals?: Totals,
): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { palette, width } = options
  const stacked = totals !== undefined || payload.definition.form === "stacked_bar"
  const layout = barLayout(data, enc, palette.nameFor, Boolean(payload.definition.style?.sort))
  const panel = barPanel(data, enc, unit, palette, {
    stacked,
    layout,
    plotWidth: width - GRID_LEFT - GRID_RIGHT,
    totals,
  })
  const refs = enc.reference_lines ?? []
  applyReferenceLines(panel.series, refs, unit, enc, palette, {
    horizontalBars: layout.horizontal,
  })
  // ECharts drops a mark line outside the axis, so the value axis stretches to every reference value.
  const refValues = totals?.share ? [] : refs.filter(isValueLine).map((line) => Number(line.value))
  const valueSide = widened(
    layout.horizontal ? panel.xAxis : panel.yAxis,
    ...barExtent(data, enc, stacked),
    refValues,
  )
  const xAxis = layout.horizontal ? valueSide : panel.xAxis
  const yAxis = layout.horizontal ? panel.yAxis : valueSide
  const legend = houseLegendFor(panel, enc, palette, width)
  const option = applyTheme(
    {
      grid: grid({
        horizontal: layout.horizontal,
        legendHeight: legend.height,
        leftInset: layout.horizontal
          ? 0
          : tiltInset(layout.categories, width - GRID_LEFT - GRID_RIGHT),
      }),
      xAxis,
      yAxis,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(
        enc,
        palette,
        unit,
        "shadow",
        undefined,
        referenceTooltip(payload, palette),
      ),
      series: [...panel.series, ...panel.markers],
    },
    palette.theme,
  )
  return {
    option,
    height: options.height ?? barHeight(layout, panel.series.length, stacked) + legend.height,
  }
}
