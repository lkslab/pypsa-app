/** Tooltips showing display names and scaled amounts: an axis trigger with a header line, or one item. */
import type {
  DefaultLabelFormatterCallbackParams,
  TooltipComponentFormatterCallbackParams,
  TooltipComponentOption,
} from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartStyle } from "../style"
import { quantityParts } from "./format"
import { seriesDimension, xDimension } from "./series"
import { tooltipCard } from "./theme"
import type { Encoding } from "./types"

export type TooltipParams = DefaultLabelFormatterCallbackParams

export const escapeHtml = (text: string): string =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")

/** A position as degrees east and north. */
export function formatLonLat(lon: number, lat: number): string {
  return `${Math.abs(lon).toFixed(2)}°${lon < 0 ? "W" : "E"}, ${Math.abs(lat).toFixed(2)}°${lat < 0 ? "S" : "N"}`
}

/** The number in bold with the unit beside it; a dash for a missing value. */
export function formatValue(value: number | null, unit: string | null | undefined): string {
  if (value === null) return "<b>–</b>"
  const parts = quantityParts(value, unit)
  return `${parts.number ? `<b>${parts.number}</b>` : ""}${parts.unit ? ` ${escapeHtml(parts.unit)}` : ""}`
}

/** A point's number: the value itself, or slot `index` of a pair or triple; null for anything else. */
export function numberAt(p: TooltipParams, index: number): number | null {
  const value = p.value
  if (typeof value === "number") return Number.isFinite(value) ? value : null
  if (Array.isArray(value)) {
    const slot = value[index]
    return typeof slot === "number" && Number.isFinite(slot) ? slot : null
  }
  return null
}

const marker = (p: TooltipParams): string => (typeof p.marker === "string" ? p.marker : "")

export interface AxisTooltipSpec {
  theme: ChartTheme
  pointer: "shadow" | "cross"
  /** The header line from the first point under the pointer. */
  header: (first: TooltipParams) => string
  /** The display name of a point's series; empty to show the value alone. */
  series: (p: TooltipParams) => string
  unit: string | null | undefined
  /** Where the number sits in a point's value when it is a pair or triple. */
  valueIndex: number
}

export function axisTooltip(spec: AxisTooltipSpec): TooltipComponentOption {
  const text = (p: TooltipParams) => {
    const name = escapeHtml(spec.series(p))
    return `${marker(p)}${name ? `${name} ` : ""}${formatValue(numberAt(p, spec.valueIndex), spec.unit)}`
  }
  // The mount bolds the row whose data-series matches the hovered series.
  const row = (p: TooltipParams) => `<div data-series="${p.seriesIndex}">${text(p)}</div>`
  return {
    ...tooltipCard(spec.theme),
    trigger: "axis",
    axisPointer:
      spec.pointer === "cross" ? { type: "cross", animation: false } : { type: "shadow" },
    formatter: (params: TooltipComponentFormatterCallbackParams) => {
      if (!Array.isArray(params)) return text(params)
      if (params.length === 0) return ""
      return escapeHtml(spec.header(params[0])) + params.map(row).join("")
    },
  }
}

export function itemTooltip(
  line: (p: TooltipParams) => string,
  theme: ChartTheme,
): TooltipComponentOption {
  return {
    ...tooltipCard(theme),
    trigger: "item",
    formatter: (params: TooltipComponentFormatterCallbackParams) => {
      const p = Array.isArray(params) ? params[0] : params
      return p ? line(p) : ""
    },
  }
}

/** The x label of a time point: its ISO stamp, date and time apart. */
function timeLabel(p: TooltipParams): string {
  const value = p.value
  const iso = Array.isArray(value) ? value[0] : undefined
  return typeof iso === "string" ? iso.replace("T", " ") : p.name
}

/** The axis tooltip of a table chart: the category's or time's label as the header, series by display name, the table's unit. */
export function tableTooltip(
  enc: Encoding,
  style: ChartStyle,
  unit: string | null | undefined,
  pointer: AxisTooltipSpec["pointer"],
  header?: AxisTooltipSpec["header"],
): TooltipComponentOption {
  const x = xDimension(enc)
  const series = seriesDimension(enc)
  return axisTooltip({
    theme: style.theme,
    pointer,
    header: header ?? ((first) => (enc.time ? timeLabel(first) : style.nameFor(first.name, x))),
    series: (p) => (enc.series ? style.nameFor(p.seriesName ?? "", series) : ""),
    unit,
    valueIndex: 1,
  })
}
