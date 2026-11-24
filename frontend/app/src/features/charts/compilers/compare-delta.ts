import type { BarSeriesOption } from "echarts"
import {
  categoryAxis,
  DEFAULT_HEIGHT,
  grid,
  GRID_LEFT,
  GRID_RIGHT,
  tiltInset,
  valueAxis,
} from "./axes"
import { compileBar } from "./bar"
import {
  CHANGE,
  ENERGY_BALANCE,
  memberIds,
  NETWORK,
  PERCENT,
  valuesFrom,
  type CompareKnobs,
} from "./compare"
import { compileFacets } from "./facets"
import { axisScale, formatQuantity } from "./format"
import { columnIndex, finite, label, TOTAL, VALUE, type Row } from "./series"
import { applyTheme, FONT, groundStrip, INK, textStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip } from "./tooltip"
import type { Compiled, CompileOptions, TablePayload } from "./types"

/** Relative slack of the zero test, as on the server. */
const NOISE = 1e-9

export interface Waterfall {
  start: number
  steps: { group: string; change: number }[]
  end: number
}

const side = (value: number, floor: number): number =>
  Number(value > floor) - Number(value < -floor)

/** Whether the running total from `start` through `steps` crosses zero, mirroring the server's `waterfall_crosses_zero`. */
export function crossesZero(start: number, steps: number[]): boolean {
  const floor = NOISE * Math.max(1, Math.abs(start), ...steps.map(Math.abs))
  let seen = side(start, floor)
  let total = start
  for (const step of steps) {
    total += step
    const now = side(total, floor)
    if (now === 0) continue
    if (seen !== 0 && seen !== now) return true
    seen = now
  }
  return false
}

/**
 * The bridge of a one-member delta table, null when it cannot bridge or the running total would cross zero.
 */
export function waterfallSteps(rows: Row[], columns: string[]): Waterfall | null {
  const frame = { columns, rows }
  if (!columns.includes(CHANGE) || rows.length === 0) return null
  const change = columnIndex(frame, CHANGE)
  const value = columnIndex(frame, VALUE)
  const others = columns.filter((c) => ![NETWORK, VALUE, CHANGE].includes(c))
  if (others.length > 1) return null
  const group = others.length ? columns.indexOf(others[0]) : -1
  const steps: Waterfall["steps"] = []
  let values = 0
  let changes = 0
  for (const row of rows) {
    const c = finite(row[change])
    const v = finite(row[value])
    if (c === null || v === null) return null
    steps.push({ group: group < 0 ? TOTAL : label(row[group]), change: c })
    values += v
    changes += c
  }
  const start = values - changes
  if (
    crossesZero(
      start,
      steps.map((s) => s.change),
    )
  )
    return null
  return { start, steps, end: values }
}

function compileWaterfall(
  payload: TablePayload,
  bridge: Waterfall,
  options: CompileOptions,
): Compiled {
  const { style, width } = options
  const theme = style.theme
  const { unit } = payload
  const member = label(payload.data.rows[0][columnIndex(payload.data, NETWORK)])
  const reference = payload.reference
  if (!reference) throw new Error("a delta waterfall needs a reference member")
  const groupDim = payload.data.encoding.series ?? TOTAL
  const categories = [reference, ...bridge.steps.map((s) => s.group), member]
  // No crossing is drawn, so every bar stacks on one side of zero.
  const totals = [bridge.start]
  for (const step of bridge.steps) totals.push(totals[totals.length - 1] + step.change)
  const floor = NOISE * Math.max(1, ...totals.map(Math.abs), Math.abs(bridge.end))
  const negative = [...totals, bridge.end].some((t) => t < -floor)
  const sign = negative ? -1 : 1
  const base: (number | null)[] = [null]
  const stepBars: (number | null)[] = [null]
  bridge.steps.forEach((_, i) => {
    const from = totals[i]
    const to = totals[i + 1]
    base.push(sign * Math.min(Math.abs(from), Math.abs(to)))
    stepBars.push(sign * Math.abs(to - from))
  })
  base.push(null)
  stepBars.push(null)
  const ends = [bridge.start, ...bridge.steps.map(() => null), bridge.end]
  const border = {
    borderColor: theme.surface,
    borderWidth: INK.seam,
    borderRadius: 0,
  }
  const lettered = (text: (i: number) => string): BarSeriesOption["label"] => ({
    show: true,
    ...textStyle(theme, FONT.amount, theme.muted),
    position: negative ? "bottom" : "top",
    formatter: (p: { dataIndex: number }) => text(p.dataIndex),
  })
  const common = {
    type: "bar" as const,
    stack: "bridge",
    stackStrategy: "samesign" as const,
  }
  const series: BarSeriesOption[] = [
    {
      ...common,
      name: "base",
      silent: true,
      itemStyle: { ...border, color: "transparent" },
      data: base,
      markLine: groundStrip(theme),
    },
    {
      ...common,
      name: "steps",
      barMaxWidth: 40,
      itemStyle: { ...border },
      data: stepBars.map((v, i) => ({
        value: v,
        itemStyle: {
          ...border,
          color:
            (bridge.steps[i - 1]?.change ?? 0) >= 0 ? theme.categorical[0] : theme.categorical[1],
        },
      })),
      label: lettered((i) => {
        const change = bridge.steps[i - 1]?.change
        return change === undefined ? "" : `${change > 0 ? "+" : ""}${formatQuantity(change, unit)}`
      }),
      labelLayout: { hideOverlap: true },
    },
    {
      ...common,
      name: "totals",
      barMaxWidth: 40,
      itemStyle: { ...border, color: theme.steel },
      data: ends,
      label: lettered((i) => {
        const total = ends[i]
        return total === null ? "" : formatQuantity(total, unit)
      }),
    },
  ]
  const scale = axisScale(Math.max(...totals.map(Math.abs), Math.abs(bridge.end)), unit)
  const plotWidth = width - GRID_LEFT - GRID_RIGHT
  const name = (id: string, i: number) =>
    i === 0
      ? style.nameFor(reference, NETWORK)
      : i === categories.length - 1
        ? style.nameFor(member, NETWORK)
        : style.nameFor(id, groupDim)
  const option = applyTheme(
    {
      grid: grid({
        horizontal: false,
        legendHeight: 0,
        leftInset: tiltInset(categories, plotWidth),
      }),
      xAxis: {
        ...categoryAxis(categories, theme, {
          horizontal: false,
          plotWidth,
          label: (id) => name(id, categories.indexOf(id)),
        }),
        axisLine: { show: false },
      },
      yAxis: valueAxis(scale, theme),
      tooltip: itemTooltip((p) => {
        const i = p.dataIndex
        const step = bridge.steps[i - 1]
        const shown = step ? step.change : ends[i]
        const title = name(categories[i], i)
        return `${escapeHtml(title)} ${formatValue(shown ?? null, unit)}`
      }, theme),
      series,
    },
    theme,
  )
  return { option, height: options.height ?? DEFAULT_HEIGHT }
}

/** The delta form: the waterfall where one member can be bridged, else the stacked change per member. */
export function compileCompareDelta(
  payload: TablePayload,
  knobs: CompareKnobs,
  options: CompileOptions,
): Compiled {
  const { data } = payload
  if (
    knobs.relative !== "percent_change" &&
    !data.encoding.facet &&
    memberIds(payload).length === 1
  ) {
    const bridge = waterfallSteps(data.rows, data.columns)
    if (bridge) return compileWaterfall(payload, bridge, options)
  }
  // The reference's own change line would repeat the changes.
  const changes = {
    ...payload,
    reference: null,
    unit: knobs.relative === "percent_change" ? PERCENT : payload.unit,
    data: { ...data, ...valuesFrom(data, CHANGE) },
  }
  // A faceted delta draws the stacked change per panel.
  if (data.encoding.facet) return compileFacets(changes, options, "delta")
  return compileBar(changes, options, {
    net: knobs.metric !== ENERGY_BALANCE,
    share: false,
  })
}
