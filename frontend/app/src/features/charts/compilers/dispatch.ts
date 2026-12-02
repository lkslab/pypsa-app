/** Dispatch of one carrier over time: storage power with its state of charge, or a generator's output. */
import type { DataZoomComponentOption, LineSeriesOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import {
  type CartesianAxis,
  clampHeight,
  DEFAULT_HEIGHT,
  GRID_LEFT,
  GRID_RIGHT,
  niceBounds,
  timeAxis,
  UNIT_BAND,
  valueAxis,
} from "./axes"
import { formatNumber, formatQuantity, type AxisScale } from "../format"
import { parseColor } from "@/lib/registry/colour"
import { applyTheme, FONT, INK, textStyle } from "./theme"
import { axisTooltip } from "./tooltip"
import type { Compiled, Compiler } from "./types"

/** The band under the plots the zoom slider sits in. */
export const SLIDER_PX = 40
/** The room the bottom panel's time labels take between it and the slider. */
export const TIME_LABELS_PX = 24
/** The gap between the stacked panels, for the lower panel's unit name. */
export const PANEL_GAP_PX = 28
const POWER_PX = 200
const SOC_PX = 150
const SINGLE_PX = 300
const SLIDER_HEIGHT = 24
/** Room left of a stacked panel's plot for its tick labels, equal on both so the plots align. */
const STACKED_LEFT = 56
const ENVELOPE_OPACITY = 0.15
const AREA_OPACITY = 0.7
const FILLER_ALPHA = 0.25
const SOC_NAME = "State of charge"
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

type Values = (number | null)[]
type Pairs = [string, number | null][]
type MarkData = NonNullable<NonNullable<LineSeriesOption["markLine"]>["data"]>
type LabelPosition = "insideEndTop" | "insideEndBottom"

const maxAbs = (...lists: Values[]): number =>
  Math.max(0, ...lists.flatMap((list) => list.map((v) => (v === null ? 0 : Math.abs(v)))))

/** A theme colour at `alpha`, as the rgba string ECharts reads. */
function withAlpha(color: string, alpha: number): string {
  const rgb = parseColor(color)
  if (!rgb) throw new Error(`not a solid colour: ${color}`)
  return `rgba(${rgb.join(", ")}, ${alpha})`
}

/** `05 Mar, 14:00` from an ISO stamp, read off the text so the zone cannot shift it. */
function stampLabel(iso: string): string {
  const match = /^\d{4}-(\d\d)-(\d\d)[T ](\d\d):(\d\d)/.exec(iso)
  if (!match) return iso
  return `${match[2]} ${MONTHS[Number(match[1]) - 1]}, ${match[3]}:${match[4]}`
}

/** An axis in the payload's own unit, named with it and unscaled. */
const plainScale = (name: string): AxisScale => ({ divisor: 1, unit: name, format: formatNumber })

/** One measurement: a solid step line with its max and min envelopes, all in the carrier colour. */
function measurement(name: string, data: Pairs, color: string): LineSeriesOption[] {
  const base = { type: "line", showSymbol: false, step: "end", itemStyle: { color }, data } as const
  const envelope = (sampling: "max" | "min"): LineSeriesOption => ({
    ...base,
    name: `_${name}${sampling}`,
    sampling,
    lineStyle: { color, width: 0 },
    areaStyle: { color, opacity: ENVELOPE_OPACITY },
    z: 2,
    silent: true,
    tooltip: { show: false },
  })
  return [
    {
      ...base,
      name,
      sampling: "average",
      lineStyle: { color, width: 1 },
      areaStyle: { color, opacity: AREA_OPACITY },
      z: 3,
    },
    envelope("max"),
    envelope("min"),
  ]
}

/** A dashed capacity line with its label over a surface halo. */
function capacityLine(
  value: number,
  text: string,
  position: LabelPosition,
  color: string,
  theme: ChartTheme,
): MarkData[number] {
  return {
    yAxis: value,
    lineStyle: { color, width: INK.edge, type: "dashed" },
    label: {
      show: true,
      formatter: text,
      position,
      ...textStyle(theme, FONT.text, color),
      textBorderColor: theme.surface,
      textBorderWidth: INK.halo,
    },
  }
}

const markLine = (data: MarkData): LineSeriesOption["markLine"] => ({
  symbol: "none",
  silent: true,
  animation: false,
  data,
})

/** The slider and the inside zoom, both over `axes`; ECharts resamples in place. */
function zoom(theme: ChartTheme, axes: number[]): DataZoomComponentOption[] {
  return [
    {
      type: "slider",
      xAxisIndex: axes,
      bottom: (SLIDER_PX - SLIDER_HEIGHT) / 2,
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

export const compileDispatch: Compiler<"dispatch"> = (payload, options): Compiled => {
  const { data } = payload
  const { theme } = options.style
  const generator = data.form === "generator"
  const stacked = !generator && data.layout === "stacked"
  const color = options.style.colorFor(data.carrier, "carrier")
  const pairs = (values: Values): Pairs => data.snapshots.map((iso, i) => [iso, values[i] ?? null])

  const soc = data.state_of_charge ?? []
  const power = generator ? [data.output] : [data.discharge, data.charge]
  const capacity = data.power_capacity ?? null
  const hasCapacity = capacity !== null && capacity > 0
  const ceiling = niceBounds(0, Math.max(capacity ?? 0, maxAbs(...power))).max
  const step = niceBounds(0, ceiling).interval
  const energyCeiling = niceBounds(0, Math.max(data.energy_capacity ?? 0, maxAbs(soc))).max

  const natural = generator
    ? DEFAULT_HEIGHT
    : clampHeight(
        stacked
          ? UNIT_BAND + POWER_PX + PANEL_GAP_PX + SOC_PX + TIME_LABELS_PX + SLIDER_PX
          : UNIT_BAND + SINGLE_PX + SLIDER_PX,
      )
  const height = options.height ?? natural

  const unitName = generator ? data.power_unit : `${data.power_unit} · discharge up, charge down`
  const low = generator
    ? Math.floor(Math.min(0, ...data.output.map((v) => v ?? 0)) / step) * step
    : -ceiling
  const yAxis: CartesianAxis[] = [
    { ...valueAxis(plainScale(unitName), theme), min: low, max: ceiling, interval: step },
  ]
  const xAxes: CartesianAxis[] = [{ ...timeAxis(theme), gridIndex: 0 }]
  const series: LineSeriesOption[] = generator
    ? measurement("Output", pairs(data.output), color)
    : [
        ...measurement("Discharge", pairs(data.discharge), color),
        ...measurement("Charge", pairs(data.charge), color),
      ]

  if (hasCapacity) {
    const shown = formatQuantity(capacity, data.power_unit)
    const lines = generator
      ? [capacityLine(capacity, `capacity ${shown}`, "insideEndTop", color, theme)]
      : [
          capacityLine(
            capacity,
            `+${shown}`,
            stacked ? "insideEndTop" : "insideEndBottom",
            color,
            theme,
          ),
          capacityLine(-capacity, `−${shown}`, "insideEndTop", color, theme),
        ]
    series[0].markLine = markLine(lines)
  }

  let grid: object | object[] = {
    left: GRID_LEFT,
    right: GRID_RIGHT,
    top: UNIT_BAND,
    bottom: SLIDER_PX,
    containLabel: true,
  }
  let axisPointer: object | undefined

  if (!generator) {
    const energyUnit = data.energy_unit ?? ""
    const lineColor = stacked ? color : theme.ink
    const socSeries: LineSeriesOption = {
      type: "line",
      name: SOC_NAME,
      showSymbol: false,
      sampling: "average",
      itemStyle: { color: lineColor },
      lineStyle: { color: lineColor, width: stacked ? 1.5 : INK.mark },
      z: 3,
      data: pairs(soc),
    }
    if (data.energy_capacity != null)
      socSeries.markLine = markLine([
        capacityLine(
          data.energy_capacity,
          `capacity ${formatQuantity(data.energy_capacity, energyUnit)}`,
          "insideEndTop",
          lineColor,
          theme,
        ),
      ])
    const socAxis: CartesianAxis = {
      ...valueAxis(plainScale(`${energyUnit} · state of charge`), theme),
      min: 0,
      max: energyCeiling,
      interval: niceBounds(0, energyCeiling).interval,
    }
    if (stacked) {
      const avail = height - UNIT_BAND - PANEL_GAP_PX - TIME_LABELS_PX - SLIDER_PX
      const upper = Math.round((avail * POWER_PX) / (POWER_PX + SOC_PX))
      const panel = { left: STACKED_LEFT, right: GRID_RIGHT, containLabel: false }
      grid = [
        { ...panel, top: UNIT_BAND, height: upper },
        { ...panel, top: UNIT_BAND + upper + PANEL_GAP_PX, height: avail - upper },
      ]
      xAxes[0].axisLabel = { ...xAxes[0].axisLabel, show: false }
      xAxes.push({ ...timeAxis(theme), gridIndex: 1 })
      yAxis.push({ ...socAxis, gridIndex: 1 })
      Object.assign(socSeries, { xAxisIndex: 1, yAxisIndex: 1 })
      axisPointer = { link: [{ xAxisIndex: "all" }] }
    } else {
      yAxis.push({
        ...socAxis,
        position: "right",
        splitLine: { show: false },
        nameTextStyle: { ...socAxis.nameTextStyle, align: "right" },
      })
      Object.assign(socSeries, { xAxisIndex: 0, yAxisIndex: 1 })
    }
    series.push(socSeries)
  }

  const units: Record<string, string | null | undefined> = { [SOC_NAME]: data.energy_unit }
  const tooltip = axisTooltip({
    theme,
    pointer: "cross",
    header: (p) => stampLabel(String((p.value as unknown[])[0])),
    series: (p) => p.seriesName ?? "",
    // One unit per series, and no envelope rows whatever the tooltip does with `show: false`.
    unit: (p) => {
      const name = p.seriesName ?? ""
      return name in units ? units[name] : data.power_unit
    },
    keep: (p) => !(p.seriesName ?? "").startsWith("_"),
    valueIndex: 1,
  })

  const axes = xAxes.map((_, index) => index)
  series.forEach((entry) => {
    entry.xAxisIndex ??= 0
    entry.yAxisIndex ??= 0
  })
  const option = applyTheme(
    {
      grid,
      xAxis: xAxes.map((axis): CartesianAxis => ({
        ...axis,
        axisLine: { ...axis.axisLine, onZero: false },
      })),
      yAxis,
      ...(axisPointer && { axisPointer }),
      tooltip,
      dataZoom: zoom(theme, axes),
      series,
    },
    theme,
  )
  return { option, height }
}
