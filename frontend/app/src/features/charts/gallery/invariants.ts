/** The house-style invariants of a compiled option, the gallery's proof that every compiler used the helpers. */
import type { EChartsOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { parseColor } from "@/lib/registry/colour"
import { CHART_FONT, FONT, INK } from "../compilers/theme"

type Node = Record<string, unknown>

/** The sizes a text may take: the house sizes and ECharts' own 12 default. */
const SIZES: readonly number[] = [FONT.text, FONT.amount, FONT.credit, 12]
/** Keys whose object is a text style (a label carries its font inline). */
const TEXT_KEYS = new Set([
  "textStyle",
  "label",
  "axisLabel",
  "nameTextStyle",
  "upperLabel",
  "edgeLabel",
  "endLabel",
  "subtextStyle",
])

const isNode = (value: unknown): value is Node =>
  typeof value === "object" && value !== null && !Array.isArray(value)

const list = (value: unknown): Node[] =>
  (Array.isArray(value) ? value : value === undefined ? [] : [value]).filter(isNode)

/** Every text style, label and axis label resolves to the chart font at a house size, on its own or from the root. */
function fontViolations(root: Node, out: string[]): void {
  const rootStyle = isNode(root.textStyle) ? root.textStyle : {}
  if (!isNode(root.textStyle)) out.push("textStyle: the option has no root text style")
  const visit = (value: unknown, path: string, isText: boolean): void => {
    if (Array.isArray(value)) {
      value.forEach((item, i) => visit(item, `${path}[${i}]`, isText))
      return
    }
    if (!isNode(value)) return
    if (isText && value.show !== false) {
      const family = value.fontFamily ?? rootStyle.fontFamily
      if (family !== CHART_FONT)
        out.push(`${path}: font family is ${String(family)}, not the chart font`)
      const size = value.fontSize ?? rootStyle.fontSize
      if (typeof size !== "number" || !SIZES.includes(size))
        out.push(`${path}: font size ${String(size)} is not a house size`)
    }
    for (const [key, child] of Object.entries(value)) {
      if (key === "rich") {
        for (const [name, style] of Object.entries(isNode(child) ? child : {}))
          visit(style, `${path}.rich.${name}`, true)
      } else {
        visit(child, `${path}.${key}`, TEXT_KEYS.has(key) && !isText)
      }
    }
  }
  for (const [key, child] of Object.entries(root)) visit(child, key, TEXT_KEYS.has(key))
}

/** Every text element of the option's `graphic` (nested in groups) is in the chart font at a house size, in the ink. */
function graphicViolations(root: Node, theme: ChartTheme, out: string[]): void {
  const visit = (value: unknown, path: string): void => {
    if (Array.isArray(value)) {
      value.forEach((item, i) => visit(item, `${path}[${i}]`))
      return
    }
    if (!isNode(value)) return
    if (value.type === "text") {
      const style = isNode(value.style) ? value.style : {}
      if (style.fontFamily !== CHART_FONT)
        out.push(`${path}: text font family is ${String(style.fontFamily)}, not the chart font`)
      if (typeof style.fontSize !== "number" || !SIZES.includes(style.fontSize))
        out.push(`${path}: text font size ${String(style.fontSize)} is not a house size`)
      if (style.fill !== theme.ink)
        out.push(`${path}: text fill ${String(style.fill)} is not the ink`)
    }
    visit(value.elements, `${path}.elements`)
    visit(value.children, `${path}.children`)
  }
  visit(root.graphic, "graphic")
}

const seriesOf = (option: Node): Node[] => list(option.series)

function barViolations(option: Node, theme: ChartTheme, out: string[]): void {
  seriesOf(option).forEach((series, i) => {
    if (series.type !== "bar") return
    const style = isNode(series.itemStyle) ? series.itemStyle : {}
    const stacked = series.stack !== undefined
    const color = stacked ? theme.surface : theme.ink
    const width = stacked ? INK.seam : INK.edge
    if (style.borderColor !== color || style.borderWidth !== width)
      out.push(
        `series[${i}]: ${stacked ? "stacked" : "unstacked"} bar border is ${String(style.borderColor)} at ${String(style.borderWidth)}, not ${color} at ${width}`,
      )
  })
}

const hasMarkBorder = (style: unknown, theme: ChartTheme): boolean =>
  isNode(style) && style.borderColor === theme.ink && style.borderWidth === INK.mark

function markViolations(option: Node, theme: ChartTheme, out: string[]): void {
  seriesOf(option).forEach((series, i) => {
    const kind =
      series.type === "pie" ? "pie slice" : series.type === "sankey" ? "sankey node" : undefined
    if (!kind) return
    list(series.data).forEach((item, n) => {
      if (!hasMarkBorder(item.itemStyle ?? series.itemStyle, theme))
        out.push(`series[${i}].data[${n}]: ${kind} lacks the ${INK.mark} ink border`)
    })
  })
}

function legendViolations(option: Node, out: string[]): void {
  list(option.legend).forEach((legend, i) => {
    const border = isNode(legend.itemStyle) ? legend.itemStyle.borderWidth : undefined
    if (
      legend.icon !== "rect" ||
      legend.itemWidth !== 10 ||
      legend.itemHeight !== 10 ||
      border !== 1
    )
      out.push(`legend[${i}]: not a rect swatch of 10x10 with a border of 1`)
  })
}

/** Whether a bar series draws the ground strip, which covers a category spine. */
const hasGroundStrip = (option: Node): boolean =>
  seriesOf(option).some((series) =>
    list(isNode(series.markLine) ? series.markLine.data : undefined).some(
      (line) => isNode(line.lineStyle) && line.lineStyle.width === INK.groundInk,
    ),
  )

function axisViolations(option: Node, out: string[]): void {
  for (const dim of ["xAxis", "yAxis"] as const) {
    list(option[dim]).forEach((axis, i) => {
      const at = `${dim}[${i}]`
      const type = axis.type ?? (dim === "xAxis" ? "category" : "value")
      const line = isNode(axis.axisLine) ? axis.axisLine.show : undefined
      const grid = isNode(axis.splitLine) ? axis.splitLine.show : undefined
      if (type === "category" || type === "time") {
        if (line === false && !hasGroundStrip(option)) out.push(`${at}: ${type} axis has no spine`)
        if (grid === true) out.push(`${at}: ${type} axis has a split line`)
      } else if (type === "value" || type === "log") {
        if (grid !== true) out.push(`${at}: ${type} axis has no split line`)
        if (line === true || line === undefined) out.push(`${at}: ${type} axis has an axis line`)
      }
    })
  }
}

function tooltipViolations(option: Node, theme: ChartTheme, out: string[]): void {
  list(option.tooltip).forEach((tip, i) => {
    if (tip.backgroundColor !== theme.surface || tip.borderColor !== theme.steelLight)
      out.push(`tooltip[${i}]: not the surface card with a steel-light border`)
  })
}

/** A categorical visualMap draws one coloured, labelled swatch per class. */
function categoryViolations(option: Node, out: string[]): void {
  list(option.visualMap).forEach((map, i) => {
    if (map.type !== "piecewise") return
    list(map.pieces).forEach((piece, n) => {
      if (piece.value === undefined) return
      if (typeof piece.color !== "string" || piece.color === "" || typeof piece.label !== "string")
        out.push(`visualMap[${i}].pieces[${n}]: class piece lacks a colour or a label`)
    })
  })
}

const NO_COLOUR = new Set(["transparent", "none", "inherit", "auto"])

/** The `r,g,b` of a colour string, undefined when it is not a solid colour. */
const rgbOf = (color: string): string | undefined => parseColor(color)?.join(",")

/** Every theme token that is a colour. */
function themeColours(theme: ChartTheme): string[] {
  return [
    theme.ink,
    theme.muted,
    theme.land,
    theme.landBorder,
    theme.surface,
    theme.steel,
    theme.steelLight,
    theme.pale,
    ...theme.categorical,
    ...theme.sequential,
    ...theme.diverging,
    ...Object.values(theme.sectors),
  ]
}

/** The colour strings under a key ending in `color` whose RGB is outside the theme tokens and `allowed`. */
export function colourViolations(
  value: unknown,
  theme: ChartTheme,
  allowed: Iterable<string> = [],
  path = "option",
): string[] {
  const known = new Set([...themeColours(theme), ...allowed].map(rgbOf))
  const out: string[] = []
  const check = (color: unknown, at: string): void => {
    if (typeof color !== "string" || NO_COLOUR.has(color.toLowerCase())) return
    if (!known.has(rgbOf(color))) out.push(`${at}: colour ${color} is not a theme colour`)
  }
  const visit = (node: unknown, at: string): void => {
    if (Array.isArray(node)) {
      node.forEach((item, i) => visit(item, `${at}[${i}]`))
    } else if (isNode(node)) {
      for (const [key, child] of Object.entries(node)) {
        if (/colou?r$/i.test(key)) {
          if (Array.isArray(child)) child.forEach((c, i) => check(c, `${at}.${key}[${i}]`))
          else check(child, `${at}.${key}`)
        } else visit(child, `${at}.${key}`)
      }
    }
  }
  visit(value, path)
  return out
}

/** A zoom slider is styled from the theme alone, so its colours may carry alpha but not leave the tokens. */
function zoomViolations(option: Node, theme: ChartTheme, out: string[]): void {
  out.push(...colourViolations(option.dataZoom, theme, [], "dataZoom"))
}

/** The house rules the compiled `option` breaks, one line each; empty when it keeps them all. */
export function houseViolations(option: EChartsOption, theme: ChartTheme): string[] {
  const root = option as Node
  const out: string[] = []
  fontViolations(root, out)
  graphicViolations(root, theme, out)
  barViolations(root, theme, out)
  markViolations(root, theme, out)
  legendViolations(root, out)
  axisViolations(root, out)
  tooltipViolations(root, theme, out)
  categoryViolations(root, out)
  zoomViolations(root, theme, out)
  return out
}
