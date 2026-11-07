/** Bars: one bar per x category, one series per series value; many or long categories flip the chart horizontal. */
import type { BarSeriesOption } from "echarts"
import { isCarrierDimension, type ChartStyle } from "../style"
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
} from "./axes"
import { houseLegendFor } from "./legend"
import {
  align,
  partition,
  seriesDimension,
  seriesGroups,
  xDimension,
  xLabels,
  type Encoding,
  type Frame,
} from "./series"
import { applyTheme } from "./theme"
import { tableTooltip } from "./tooltip"
import type { Compiled, CompileOptions, Panel, TablePayload } from "./types"

export interface BarLayout {
  categories: string[]
  horizontal: boolean
}

/**
 * The category order and orientation the bars draw with, biggest absolute total on top, shared across facet panels.
 */
export function barLayout(frame: Frame, enc: Encoding, nameFor: ChartStyle["nameFor"]): BarLayout {
  const categories = xLabels(frame, enc)
  const dimension = xDimension(enc)
  const horizontal = goesHorizontal(
    categories.map((category) => nameFor(category, dimension)),
    enc.time,
  )
  if (!horizontal) return { categories, horizontal }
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
}

/** One bar panel over `enc.x` with one series per `enc.series` value; without a series column the bars share one colour, or take their carrier's colour when the category is a carrier. */
export function barPanel(
  frame: Frame,
  enc: Encoding,
  unit: string | null | undefined,
  style: ChartStyle,
  spec: BarPanelSpec,
): Panel {
  const { categories, horizontal } = spec.layout
  const groups = seriesGroups(frame, enc)
  const x = xDimension(enc)
  const seriesDim = seriesDimension(enc)
  const series = groups.map(({ name, frame: part }): BarSeriesOption => {
    const values = align(part, enc, categories)
    const item: BarSeriesOption = {
      type: "bar",
      name,
      barMaxWidth: BAR_MAX_WIDTH,
      emphasis: { focus: "series" },
    }
    if (enc.series) {
      item.itemStyle = { color: style.colorFor(name, seriesDim) }
      item.data = values
    } else if (isCarrierDimension(x)) {
      item.colorBy = "data"
      item.data = categories.map((category, i) => ({
        name: category,
        value: values[i],
        itemStyle: { color: style.colorFor(category, x) },
      }))
    } else {
      // One series, and the category is no carrier: colour would encode nothing, so one hue.
      item.itemStyle = { color: style.colorFor(name, seriesDim) }
      item.data = values
    }
    if (spec.stacked) {
      item.stack = "total"
      item.stackStrategy = "samesign"
    }
    return item
  })
  const category = categoryAxis(categories, style.theme, {
    horizontal,
    cols: spec.cols,
    plotWidth: spec.plotWidth,
    label: (id) => style.nameFor(id, x),
  })
  const value = valueAxis(unit, style.theme, { horizontal })
  return {
    xAxis: horizontal ? value : category,
    yAxis: horizontal ? category : value,
    series,
    legend: enc.series ? groups.map((group) => group.name) : [],
  }
}

/** The natural height: a fixed slot for vertical bars, one that grows per category (and per series, unstacked) for horizontal ones. */
export function barHeight(layout: BarLayout, seriesCount: number, stacked: boolean): number {
  if (!layout.horizontal) return DEFAULT_HEIGHT
  return clampHeight(80 + layout.categories.length * (10 + 9 * (stacked ? 1 : seriesCount)))
}

export function compileBar(payload: TablePayload, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { style, width } = options
  const stacked = payload.definition.form === "stacked_bar"
  const layout = barLayout(data, enc, style.nameFor)
  const panel = barPanel(data, enc, unit, style, {
    stacked,
    layout,
    plotWidth: width - GRID_LEFT - GRID_RIGHT,
  })
  const legend = houseLegendFor(panel, enc, style, width)
  const option = applyTheme(
    {
      grid: grid({
        horizontal: layout.horizontal,
        legendHeight: legend.height,
        leftInset: layout.horizontal
          ? 0
          : tiltInset(layout.categories, width - GRID_LEFT - GRID_RIGHT),
      }),
      xAxis: panel.xAxis,
      yAxis: panel.yAxis,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(enc, style, unit, "shadow"),
      series: panel.series,
    },
    style.theme,
  )
  return {
    option,
    height: options.height ?? barHeight(layout, panel.series.length, stacked) + legend.height,
  }
}
