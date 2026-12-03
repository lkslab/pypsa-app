/** Duration curves: each series sorted descending and sampled onto one shared grid of shares of snapshots. */
import type { LineSeriesOption } from "echarts"
import type { ChartPalette } from "../palette"
import { DEFAULT_HEIGHT, grid, valueAxis } from "./axes"
import { axisScale, formatNumber } from "../format"
import { applyMarks } from "./duration-marks"
import { applyReferenceLines } from "./reference-lines"
import { houseLegendFor } from "./legend"
import {
  finiteValues,
  maxMagnitude,
  seriesDimension,
  seriesGroups,
  type Encoding,
  type Frame,
} from "./series"
import { applyTheme } from "./theme"
import { tableTooltip } from "./tooltip"
import type { Compiled, CompileOptions, Panel, ReferenceLine, TablePayload } from "./types"

export const MAX_POINTS = 500
const MIN_GRID = 2
const SHARE_AXIS = "Share of snapshots (%)"

const linspace = (count: number): number[] =>
  Array.from({ length: count }, (_, i) => (100 * i) / (count - 1))

/** The value of a descending curve at `share` percent, linearly between its own evenly spaced points. */
function sample(values: number[], share: number): number {
  if (values.length === 1) return values[0]
  const position = (share / 100) * (values.length - 1)
  const i = Math.min(values.length - 2, Math.floor(position))
  const t = position - i
  return values[i] + t * (values[i + 1] - values[i])
}

const round = (value: number, digits: number) => Number(value.toFixed(digits))

/** One descending curve per series over 0-100 % of snapshots, every curve on the same grid of at most `MAX_POINTS` shares. */
export function durationPanel(
  frame: Frame,
  enc: Encoding,
  unit: string | null | undefined,
  palette: ChartPalette,
  lines: ReferenceLine[] = [],
): Panel {
  const seriesDim = seriesDimension(enc)
  const curves = seriesGroups(frame, enc).map(({ name, frame: part }) => {
    const values = finiteValues(part).sort((a, b) => b - a)
    if (values.length === 0) throw new Error(`series "${name}" has no values to sort`)
    return { name, values }
  })
  const points = Math.max(
    MIN_GRID,
    Math.min(MAX_POINTS, Math.max(...curves.map((curve) => curve.values.length))),
  )
  const shares = linspace(points)
  const series = curves.map(({ name, values }): LineSeriesOption => {
    const color = palette.colorFor(name, seriesDim)
    return {
      type: "line",
      name,
      showSymbol: false,
      emphasis: { focus: "series" },
      itemStyle: { color },
      lineStyle: { color },
      data: shares.map((share) => [round(share, 3), round(sample(values, share), 6)]),
    }
  })
  if (lines.length > 0) applyMarks(series, curves, lines, unit, palette, seriesDim)
  applyReferenceLines(series, lines, unit, enc, palette)
  const peak = maxMagnitude(frame)
  const xAxis = {
    ...valueAxis(axisScale(100, SHARE_AXIS), palette.theme, {
      horizontal: true,
    }),
    min: 0,
    max: 100,
  }
  return {
    xAxis,
    yAxis: valueAxis(axisScale(peak, unit), palette.theme),
    series,
    legend: enc.series ? curves.map((curve) => curve.name) : [],
  }
}

export function compileDurationCurve(payload: TablePayload, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const enc = data.encoding
  const { palette, width } = options
  const panel = durationPanel(data, enc, unit, palette, enc.reference_lines ?? [])
  const legend = houseLegendFor(panel, enc, palette, width)
  const option = applyTheme(
    {
      grid: grid({
        horizontal: false,
        xTitle: true,
        legendHeight: legend.height,
      }),
      xAxis: panel.xAxis,
      yAxis: panel.yAxis,
      ...(legend.legend && { legend: legend.legend }),
      tooltip: tableTooltip(
        enc,
        palette,
        unit,
        "cross",
        (first) => `${formatNumber(shareOf(first.value))} % of snapshots`,
      ),
      series: panel.series,
    },
    palette.theme,
  )
  return { option, height: options.height ?? DEFAULT_HEIGHT + legend.height }
}

const shareOf = (value: unknown): number =>
  Array.isArray(value) && typeof value[0] === "number" ? value[0] : 0
