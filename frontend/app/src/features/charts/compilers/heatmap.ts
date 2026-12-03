/** Heatmaps: time steps on x, one row per series value, colour by value through the theme ramp. */
import type { ContinuousVisualMapComponentOption, HeatmapSeriesOption } from "echarts"
import { clampHeight, GRID_LEFT, GRID_RIGHT, type CartesianAxis } from "./axes"
import {
  columnIndex,
  distinct,
  finite,
  label,
  ordered,
  seriesDimension,
  TOTAL,
  VALUE,
  type Cell,
} from "./series"
import { applyTheme, categoryAxisChrome, FONT, ramp, textStyle } from "./theme"
import { formatQuantity } from "../format"
import { nameLabel, quantityLabel } from "./labels"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, Encoding, TablePayload } from "./types"

const ROW_PX = 28
const CHROME_PX = 128
const GLYPH_PX = 7
const BAR_PX = 140
const BAR_GAP_PX = 10
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/

/** Short labels for timestamp steps: the date alone for whole days, else date and hour; null when the short form would repeat. */
function tickLabels(steps: string[]): string[] | null {
  if (!steps.every((step) => TIMESTAMP.test(step))) return null
  const wholeDays = steps.every((step) => /T00:00(:00)?(\.0+)?$/.test(step))
  const shown = steps.map((step) =>
    wholeDays ? step.slice(0, 10) : `${step.slice(0, 10)} ${step.slice(11, 16)}`,
  )
  return new Set(shown).size === shown.length ? shown : null
}

/** The distinct steps in frame order, sorted when they are all timestamps or all numbers. */
function orderedSteps(cells: Cell[]): Cell[] {
  const seen = new Map<string, Cell>()
  for (const cell of cells) if (!seen.has(label(cell))) seen.set(label(cell), cell)
  const steps = [...seen.values()]
  if (steps.every((step) => typeof step === "number")) return steps.sort((a, b) => a - b)
  if (steps.every((step) => typeof step === "string" && TIMESTAMP.test(step)))
    return steps.sort((a, b) => (label(a) < label(b) ? -1 : 1))
  return steps
}

export function compileHeatmap(payload: TablePayload, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const enc: Encoding = data.encoding
  const { palette } = options
  if (!enc.x) throw new Error("a heatmap needs an x column")
  const x = columnIndex(data, enc.x)
  const values = columnIndex(data, VALUE)
  const stepLabels = orderedSteps(data.rows.map((row) => row[x])).map(label)
  const shown = tickLabels(stepLabels) ?? stepLabels
  const stepIndex = new Map(stepLabels.map((step, i) => [step, i]))
  const seriesDim = seriesDimension(enc)
  const members = enc.series ? ordered(distinct(data, enc.series), enc.series_order) : [TOTAL]
  const memberIndex = new Map(members.map((member, i) => [member, i]))
  const series = enc.series ? columnIndex(data, enc.series) : -1
  const cells: [number, number, number][] = []
  for (const row of data.rows) {
    const cell = finite(row[values])
    if (cell === null) continue
    cells.push([
      stepIndex.get(label(row[x]))!,
      memberIndex.get(series < 0 ? TOTAL : label(row[series]))!,
      cell,
    ])
  }
  const present = cells.map((cell) => cell[2])
  let low = present.length ? Math.min(...present) : 0
  let high = present.length ? Math.max(...present) : 0
  const diverging = low < 0 && high > 0
  if (diverging) {
    const bound = Math.max(-low, high)
    low = -bound
    high = bound
  }
  // Row labels are measured (no containLabel) so the plot's edges, and the colourbar centred under it, are known.
  const rowNames = members.map((member) => palette.nameFor(member, seriesDim))
  const gridLeft = GRID_LEFT + Math.max(0, ...rowNames.map((name) => name.length)) * GLYPH_PX + 8
  const plotWidth = Math.max(0, options.width - gridLeft - GRID_RIGHT)
  const ends = [low, high].map((bound) => formatQuantity(bound, unit))
  const barWidth = BAR_PX + ends.reduce((sum, end) => sum + end.length * GLYPH_PX + BAR_GAP_PX, 0)
  // Centred under the plot, shifted left only as far as keeps the whole box on the canvas.
  const centred = Math.round(gridLeft + plotWidth / 2 - barWidth / 2)
  const barLeft = Math.max(GRID_LEFT, Math.min(centred, options.width - GRID_RIGHT - barWidth))
  const colors = ramp(palette.theme, diverging)
  const visualMap: ContinuousVisualMapComponentOption = {
    type: "continuous",
    min: low,
    max: high,
    calculable: false,
    orient: "horizontal",
    itemHeight: BAR_PX,
    left: barLeft,
    bottom: 8,
    // No padding, so the box ECharts centres is exactly the bar plus its two labelled ends.
    padding: 0,
    text: [ends[1], ends[0]],
    textGap: BAR_GAP_PX,
    inRange: { color: colors },
    // The colourbar reads the controller's range: pin it to the same ramp as the cells.
    controller: { inRange: { color: colors } },
    textStyle: textStyle(palette.theme, FONT.text, palette.theme.muted),
    formatter: quantityLabel(unit),
  }
  const chrome = categoryAxisChrome(palette.theme)
  const xAxis: CartesianAxis = {
    type: "category",
    data: shown,
    splitArea: { show: true },
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    axisLabel: { ...chrome.axisLabel, hideOverlap: true },
  }
  const yAxis: CartesianAxis = {
    type: "category",
    data: members,
    inverse: true,
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    axisLabel: {
      ...chrome.axisLabel,
      formatter: nameLabel((member) => palette.nameFor(member, seriesDim)),
    },
  }
  const heatmap: HeatmapSeriesOption = { type: "heatmap", data: cells, emphasis: { focus: "self" } }
  const option = applyTheme(
    {
      grid: { left: gridLeft, right: GRID_RIGHT, top: 24, bottom: 72 },
      tooltip: itemTooltip((p) => {
        const value = p.value
        const [step, member] = Array.isArray(value) ? value : []
        const at = typeof step === "number" ? shown[step] : ""
        const who = typeof member === "number" ? palette.nameFor(members[member], seriesDim) : ""
        return `${escapeHtml([who, at].filter(Boolean).join(" · "))} ${formatValue(numberAt(p, 2), unit)}`
      }, palette.theme),
      xAxis,
      yAxis,
      visualMap,
      series: heatmap,
    },
    palette.theme,
  )
  return { option, height: options.height ?? clampHeight(CHROME_PX + ROW_PX * members.length) }
}
