/** Lines and stacked areas over a time or category x, one series per series value. */
import type { LineSeriesOption } from "echarts"
import type { ChartStyle } from "../style"
import {
  categoryAxis,
  DEFAULT_HEIGHT,
  GRID_LEFT,
  GRID_RIGHT,
  grid,
  tiltInset,
  timeAxis,
  valueAxis,
} from "./axes"
import { axisScale } from "../format"
import { houseLegendFor } from "./legend"
import {
  align,
  maxMagnitude,
  pairs,
  seriesDimension,
  seriesGroups,
  stackMagnitude,
  xDimension,
  xLabels,
  type Encoding,
  type Frame,
} from "./series"
import { applyTheme, INK } from "./theme"
import { tableTooltip } from "./tooltip"
import type { Compiled, CompileOptions, Panel, TablePayload } from "./types"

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
  style: ChartStyle,
  spec: LinePanelSpec,
): Panel {
  const groups = seriesGroups(frame, enc)
  const seriesDim = seriesDimension(enc)
  const categories = enc.time ? [] : (spec.categories ?? xLabels(frame, enc))
  const series = groups.map(({ name, frame: part }): LineSeriesOption => {
    const color = style.colorFor(name, seriesDim)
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

export function compileLine(payload: TablePayload, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { style, width } = options
  const plotWidth = width - GRID_LEFT - GRID_RIGHT
  const panel = linePanel(data, enc, unit, style, {
    area: payload.definition.form === "area",
    plotWidth,
  })
  const legend = houseLegendFor(panel, enc, style, width)
  const option = applyTheme(
    {
      grid: grid({
        horizontal: false,
        legendHeight: legend.height,
        leftInset: enc.time ? 0 : tiltInset(xLabels(data, enc), plotWidth),
      }),
      xAxis: panel.xAxis,
      yAxis: panel.yAxis,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(enc, style, unit, "cross"),
      series: panel.series,
    },
    style.theme,
  )
  return { option, height: options.height ?? DEFAULT_HEIGHT + legend.height }
}
