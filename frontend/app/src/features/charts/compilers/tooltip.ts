/** Tooltips showing display names and scaled amounts: an axis trigger with a header line, or one item. */
import type {
  DefaultLabelFormatterCallbackParams,
  TooltipComponentFormatterCallbackParams,
  TooltipComponentOption,
} from "echarts"
import { SERIES_ROW_ATTRIBUTE } from "@/components/chart/hover-row"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartPalette } from "../palette"
import { CHANGE, NETWORK, PERCENT } from "./compare"
import { quantityParts } from "../format"
import { house } from "./labels"
import { columnIndex, finite, label, seriesDimension, TOTAL, VALUE, xDimension } from "./series"
import { tooltipCard } from "./theme"
import type { Encoding, TablePayload } from "./types"

export type TooltipParams = DefaultLabelFormatterCallbackParams

export const escapeHtml = (text: string): string =>
  text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;")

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
  /** The unit of every value, or of one point's value. */
  unit: string | null | undefined | ((p: TooltipParams) => string | null | undefined)
  /** Where the number sits in a point's value when it is a pair or triple. */
  valueIndex: number
  /** An extra line of HTML after a point's value, empty for none. */
  extra?: (p: TooltipParams) => string
  /** Keeps the points that get a row; the header comes from the first one kept. */
  keep?: (p: TooltipParams) => boolean
}

export function axisTooltip(spec: AxisTooltipSpec): TooltipComponentOption {
  const unitOf = (p: TooltipParams) => (typeof spec.unit === "function" ? spec.unit(p) : spec.unit)
  const text = (p: TooltipParams) => {
    const name = escapeHtml(spec.series(p))
    const line = `${marker(p)}${name ? `${name} ` : ""}${formatValue(numberAt(p, spec.valueIndex), unitOf(p))}`
    const extra = spec.extra?.(p)
    return extra ? `${line} ${extra}` : line
  }
  const row = (p: TooltipParams) =>
    `<div ${SERIES_ROW_ATTRIBUTE}="${p.seriesIndex}">${text(p)}</div>`
  return {
    ...tooltipCard(spec.theme),
    trigger: "axis",
    axisPointer:
      spec.pointer === "cross" ? { type: "cross", animation: false } : { type: "shadow" },
    formatter: house((params: TooltipComponentFormatterCallbackParams) => {
      if (!Array.isArray(params)) return text(params)
      const kept = spec.keep ? params.filter(spec.keep) : params
      if (kept.length === 0) return ""
      return escapeHtml(spec.header(kept[0])) + kept.map(row).join("")
    }),
  }
}

export function itemTooltip(
  line: (p: TooltipParams) => string,
  theme: ChartTheme,
): TooltipComponentOption {
  return {
    ...tooltipCard(theme),
    trigger: "item",
    formatter: house((params: TooltipComponentFormatterCallbackParams) => {
      const p = Array.isArray(params) ? params[0] : params
      return p ? line(p) : ""
    }),
  }
}

/** The change against the reference with its percent, or a dash for a missing change. */
export function changeLine(
  change: number | null,
  percent: number | null,
  unit: string | null | undefined,
  referenceName: string,
): string {
  const sign = (n: number) => (n > 0 ? "+" : n < 0 ? "−" : "")
  const head = `vs ${escapeHtml(referenceName)}`
  if (change === null || !Number.isFinite(change)) return `${head} <b>–</b>`
  const amount = `${sign(change)}${formatValue(Math.abs(change), unit)}`
  const share =
    percent !== null && Number.isFinite(percent)
      ? ` (${sign(percent)}${Math.abs(percent).toFixed(1)}%)`
      : ""
  return `${head} ${amount}${share}`
}

/** What a table tooltip needs to say how a member differs from the reference. */
export interface ReferenceTooltip {
  name: string
  /** The change and its percent for a member's value in a group, null for the reference itself or a missing row. */
  changeFor: (
    member: string,
    group: string,
  ) => { change: number | null; percent: number | null } | null
}

/**
 * The reference lookup of a compare table, undefined without a reference.
 */
export function referenceTooltip(
  payload: Pick<TablePayload, "data" | "reference" | "unit">,
  palette: ChartPalette,
): ReferenceTooltip | undefined {
  const reference = payload.reference
  if (!reference) return undefined
  const { data } = payload
  const enc = data.encoding
  const memberFirst = enc.x === NETWORK
  const groupColumn = memberFirst ? enc.series : enc.x
  const network = columnIndex(data, NETWORK)
  const group = groupColumn ? columnIndex(data, groupColumn) : -1
  const value = columnIndex(data, VALUE)
  const changeAt = data.columns.indexOf(CHANGE)
  const percentUnit = payload.unit === PERCENT
  const rowOf = (member: string, name: string) =>
    data.rows.find(
      (row) => label(row[network]) === member && (group < 0 || label(row[group]) === name),
    )
  return {
    name: palette.nameFor(reference, NETWORK),
    changeFor(member, name) {
      if (member === reference) return null
      const row = rowOf(member, group < 0 ? TOTAL : name)
      if (!row) return null
      const mine = finite(row[value])
      if (changeAt >= 0) {
        const change = finite(row[changeAt])
        if (change === null || percentUnit || mine === null) return { change, percent: null }
        const base = mine - change
        return {
          change,
          percent: base === 0 ? null : (change / Math.abs(base)) * 100,
        }
      }
      const base = finite(rowOf(reference, name)?.[value] ?? null) ?? 0
      if (mine === null) return null
      const change = mine - base
      return {
        change,
        percent: base === 0 || percentUnit ? null : (change / Math.abs(base)) * 100,
      }
    },
  }
}

/** The x label of a time point: its ISO stamp, date and time apart. */
function timeLabel(p: TooltipParams): string {
  const value = p.value
  const iso = Array.isArray(value) ? value[0] : undefined
  return typeof iso === "string" ? iso.replace("T", " ") : p.name
}

/** Keeps a point with a value other than 0: a stacked area's zero fill and the empty half of a split series get no row. */
export const nonZero = (p: TooltipParams): boolean => {
  const value = numberAt(p, 1)
  return value !== null && value !== 0
}

/** The axis tooltip of a table chart: the category's or time's label as the header, series by display name, the table's unit. */
export function tableTooltip(
  enc: Encoding,
  palette: ChartPalette,
  unit: AxisTooltipSpec["unit"],
  pointer: AxisTooltipSpec["pointer"],
  header?: AxisTooltipSpec["header"],
  reference?: ReferenceTooltip,
  keep?: AxisTooltipSpec["keep"],
): TooltipComponentOption {
  const x = xDimension(enc)
  const series = seriesDimension(enc)
  const memberFirst = enc.x === NETWORK
  return axisTooltip({
    theme: palette.theme,
    pointer,
    header: header ?? ((first) => (enc.time ? timeLabel(first) : palette.nameFor(first.name, x))),
    series: (p) => (enc.series ? palette.nameFor(p.seriesName ?? "", series) : ""),
    unit,
    valueIndex: 1,
    keep,
    extra: reference
      ? (p) => {
          const member = memberFirst ? p.name : (p.seriesName ?? "")
          const group = memberFirst ? (p.seriesName ?? "") : p.name
          const found = reference.changeFor(member, group || TOTAL)
          return found
            ? changeLine(
                found.change,
                found.percent,
                typeof unit === "function" ? unit(p) : unit,
                reference.name,
              )
            : ""
        }
      : undefined,
  })
}
