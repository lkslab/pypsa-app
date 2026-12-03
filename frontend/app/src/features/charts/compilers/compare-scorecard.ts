/** The scorecard form: each cell lettered with its value and coloured by its change against the reference. */
import type {
  ContinuousVisualMapComponentOption,
  HeatmapSeriesOption,
  PiecewiseVisualMapComponentOption,
} from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { clampHeight, GRID_LEFT, GRID_RIGHT, type CartesianAxis } from "./axes"
import { CHANGE, memberIds, NETWORK, type CompareKnobs } from "./compare"
import { nameLabel, quantityLabel } from "./labels"
import { columnIndex, distinct, finite, label, VALUE } from "./series"
import { applyTheme, categoryAxisChrome, FONT, INK, ramp, textStyle } from "./theme"
import { changeLine, escapeHtml, formatValue, itemTooltip } from "./tooltip"
import type { Compiled, CompileOptions, TablePayload } from "./types"

/** The change in percent at which the ramp saturates. */
export const CLAMP = 20
const ROW_PX = 30
const CHROME_PX = 120
const GLYPH_PX = 7
const BAR_PX = 140
const BAR_GAP_PX = 10

interface Cell {
  member: string
  indicator: string
  value: number
  unit: string | null
  change: number | null
  /** The signed score the ramp reads: positive is good. */
  score: number
}

/** Positive for a change on the good side of `better`, clamped to the ramp's range. */
export function scoreOf(change: number | null, better: string): number {
  if (change === null) return 0
  const signed = better === "lower" ? -change : change
  return Math.max(-CLAMP, Math.min(CLAMP, signed))
}

function rgb(hex: string): [number, number, number] {
  const n = Number.parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

/** The WCAG relative luminance of a `#rrggbb` colour. */
function luminance(hex: string): number {
  const [r, g, b] = rgb(hex).map((c) => {
    const v = c / 255
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** The ramp's colour at `score`, interpolated between its stops the way the visual map does. */
export function rampAt(colors: string[], score: number): string {
  const at = ((score + CLAMP) / (2 * CLAMP)) * (colors.length - 1)
  const i = Math.max(0, Math.min(colors.length - 2, Math.floor(at)))
  const t = Math.max(0, Math.min(1, at - i))
  const [from, to] = [rgb(colors[i]), rgb(colors[i + 1])]
  const mix = from.map((c, k) => Math.round(c + (to[k] - c) * t))
  return `#${mix.map((c) => c.toString(16).padStart(2, "0")).join("")}`
}

/** Whichever of the theme's text colours (ink, surface) reads better on `fill`. */
export function textOn(fill: string, theme: ChartTheme): string {
  return contrast(fill, theme.ink) >= contrast(fill, theme.surface) ? theme.ink : theme.surface
}

export function compileCompareScorecard(
  payload: TablePayload,
  _knobs: CompareKnobs,
  options: CompileOptions,
): Compiled {
  const { data } = payload
  const { palette } = options
  const theme = palette.theme
  const members = memberIds(payload)
  const indicators = distinct(data, "indicator")
  const at = (name: string) => columnIndex(data, name)
  const [indicatorAt, networkAt, valueAt, unitAt, changeAt, betterAt] = [
    "indicator",
    NETWORK,
    VALUE,
    "unit",
    CHANGE,
    "better",
  ].map(at)
  const scored: Cell[] = []
  const unscored: Cell[] = []
  for (const row of data.rows) {
    const value = finite(row[valueAt])
    if (value === null) continue
    const better = label(row[betterAt])
    const change = finite(row[changeAt])
    const unit = row[unitAt] === null ? null : label(row[unitAt])
    const cell = {
      member: label(row[networkAt]),
      indicator: label(row[indicatorAt]),
      value,
      unit,
      change,
      score: scoreOf(change, better),
    }
    ;(better === "none" ? unscored : scored).push(cell)
  }
  const reference = payload.reference ?? null
  const valueOf = (member: string, indicator: string) =>
    [...scored, ...unscored].find((c) => c.member === member && c.indicator === indicator)?.value
  // The ramp's high end is the good side.
  const colors = [...ramp(theme, true)].reverse()
  const heat = (cells: Cell[], fill?: string): HeatmapSeriesOption => ({
    type: "heatmap",
    data: cells.map((cell) => ({
      value: [
        members.indexOf(cell.member),
        indicators.indexOf(cell.indicator),
        cell.score,
        cell.value,
      ],
      ...(fill && { itemStyle: { color: fill } }),
      label: { color: textOn(fill ?? rampAt(colors, cell.score), theme) },
    })),
    itemStyle: { borderColor: theme.surface, borderWidth: INK.seam },
    label: {
      show: true,
      ...textStyle(theme, FONT.text, theme.ink),
      fontWeight: "normal",
      formatter: quantityLabel<{ dataIndex: number }>(
        (p) => cells[p.dataIndex].unit,
        (p) => cells[p.dataIndex].value,
      ),
    },
    emphasis: { focus: "self" },
  })
  const series = [heat(scored), ...(unscored.length ? [heat(unscored, theme.pale)] : [])]
  const cellsOf = [scored, unscored]
  const gridLeft = GRID_LEFT + Math.max(0, ...indicators.map((name) => name.length)) * GLYPH_PX + 8
  const visualMap: ContinuousVisualMapComponentOption = {
    type: "continuous",
    min: -CLAMP,
    max: CLAMP,
    dimension: 2,
    seriesIndex: 0,
    calculable: false,
    orient: "horizontal",
    itemHeight: BAR_PX,
    left: 5,
    bottom: 8,
    padding: 0,
    text: ["better", "worse"],
    textGap: BAR_GAP_PX,
    inRange: { color: colors },
    controller: { inRange: { color: colors } },
    textStyle: textStyle(theme, FONT.text, theme.muted),
  }
  // ECharts refuses a heatmap series no visual map covers, so unscored cells get a hidden one.
  const mutedMap: PiecewiseVisualMapComponentOption = {
    type: "piecewise",
    show: false,
    dimension: 2,
    seriesIndex: 1,
    pieces: [{ min: -CLAMP, max: CLAMP }],
    inRange: { color: [theme.pale] },
  }
  const chrome = categoryAxisChrome(theme)
  const xAxis: CartesianAxis = {
    type: "category",
    data: members,
    splitArea: { show: true },
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    axisLabel: {
      ...chrome.axisLabel,
      hideOverlap: true,
      formatter: nameLabel((id) => palette.nameFor(id, NETWORK)),
    },
  }
  const yAxis: CartesianAxis = {
    type: "category",
    data: indicators,
    inverse: true,
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    axisLabel: chrome.axisLabel,
  }
  const option = applyTheme(
    {
      grid: { left: gridLeft, right: GRID_RIGHT, top: 24, bottom: 72 },
      tooltip: itemTooltip((p) => {
        const cell = cellsOf[p.seriesIndex ?? 0]?.[p.dataIndex]
        if (!cell) return ""
        const head = `${escapeHtml(cell.indicator)} · ${escapeHtml(palette.nameFor(cell.member, NETWORK))}`
        const line = `${head} ${formatValue(cell.value, cell.unit)}`
        const base = reference === null ? undefined : valueOf(reference, cell.indicator)
        if (reference === null || cell.member === reference || base === undefined) return line
        return `${line}<br>${changeLine(cell.value - base, cell.change, cell.unit, palette.nameFor(reference, NETWORK))}`
      }, theme),
      xAxis,
      yAxis,
      visualMap: unscored.length ? [visualMap, mutedMap] : visualMap,
      series,
    },
    theme,
  )
  return {
    option,
    height: options.height ?? clampHeight(CHROME_PX + ROW_PX * indicators.length),
  }
}
