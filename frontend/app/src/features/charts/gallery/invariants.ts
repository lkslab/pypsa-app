/** The house-style invariants of a compiled option, the gallery's proof that every compiler used the helpers. */
import type { EChartsOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import { parseColor } from "@/lib/registry/colour"
import { isHouseFormatter } from "../compilers/labels"
import type { Compiled } from "../compilers/types"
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

/** Series types whose figure labels its own nodes, so it needs no legend. */
const SELF_LABELLED = ["sankey", "treemap", "graph"]

/** The colour a series draws in, when it sets one explicitly: swatch, line, then series colour. */
function explicitColour(series: Node): string | undefined {
  for (const source of [series.itemStyle, series.lineStyle, series]) {
    const color = isNode(source) ? source.color : undefined
    if (typeof color === "string") return color
  }
  return undefined
}

/** Why an option may draw several named series without a legend, one reason per exemption. */
const LEGEND_EXEMPT: { reason: string; applies: (option: Node) => boolean }[] = [
  {
    reason: "a node and link figure labels its own nodes",
    applies: (option) => list(option.series).some((s) => SELF_LABELLED.includes(String(s.type))),
  },
  {
    reason: "the colour scale is the legend (heatmap, scorecard, grid, choropleth)",
    applies: (option) => list(option.visualMap).length > 0,
  },
  {
    reason: "named series all in one colour: identical swatches name nothing, the axis titles do",
    applies: (option) => {
      const colours = list(option.series)
        .filter((s) => typeof s.name === "string" && s.name !== "" && !s.name.startsWith("_"))
        .map(explicitColour)
      return colours.every((c) => c !== undefined) && new Set(colours).size === 1
    },
  },
]

/** Where the style knob puts the legend: the house bottom, the vertical right, or nowhere. */
export type LegendPlacement = "bottom" | "right" | "hidden"

/** Every legend has the shape `houseLegend` builds, at the bottom or moved right, including its marked formatter. */
function legendViolations(
  option: Node,
  out: string[],
  placement: LegendPlacement = "bottom",
): void {
  list(option.legend).forEach((legend, i) => {
    const item = isNode(legend.itemStyle) ? legend.itemStyle : {}
    const house =
      legend.type === "plain" &&
      legend.icon === "rect" &&
      legend.itemWidth === 10 &&
      legend.itemHeight === 10 &&
      legend.itemGap === 12 &&
      legend.padding === 5 &&
      (placement === "right"
        ? legend.orient === "vertical" &&
          legend.right === 0 &&
          legend.left === undefined &&
          legend.bottom === undefined
        : legend.bottom === 0 && legend.left === 0) &&
      item.borderWidth === 1 &&
      isHouseFormatter(legend.formatter)
    if (!house)
      out.push(
        `legend[${i}]: not the house legend (icon, swatch, gap, padding, position, border, formatter)`,
      )
  })
}

/** An option that draws at least two distinctly named series needs a legend, unless exempt. */
export function missingLegendViolations(
  option: Node,
  out: string[],
  placement: LegendPlacement = "bottom",
): void {
  if (placement === "hidden") return
  const names = [
    ...new Set(
      list(option.series)
        .map((s) => s.name)
        .filter((n): n is string => typeof n === "string" && n !== "" && !n.startsWith("_")),
    ),
  ]
  if (names.length < 2 || list(option.legend).length > 0) return
  if (LEGEND_EXEMPT.some((exempt) => exempt.applies(option))) return
  out.push(`legend: ${names.length} named series (${names.join(", ")}) but no house legend`)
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

/** Every `formatter` key that holds a function, anywhere in the option, is a house formatter. */
export function formatterViolations(option: EChartsOption): string[] {
  const out: string[] = []
  const visit = (node: unknown, at: string): void => {
    if (Array.isArray(node)) {
      node.forEach((item, i) => visit(item, `${at}[${i}]`))
    } else if (isNode(node)) {
      for (const [key, child] of Object.entries(node)) {
        const here = at ? `${at}.${key}` : key
        if (key === "formatter" && typeof child === "function") {
          if (!isHouseFormatter(child))
            out.push(`${here}: a function formatter that is not a house formatter`)
        } else visit(child, here)
      }
    }
  }
  visit(option, "")
  return out
}

/** Every tooltip that is shown, at the root or on a series, has a house formatter. */
export function tooltipFormatterViolations(option: EChartsOption): string[] {
  const out: string[] = []
  const check = (tip: Node, at: string): void => {
    if (tip.show !== false && !isHouseFormatter(tip.formatter))
      out.push(`${at}: the tooltip formatter is not a house formatter`)
  }
  list((option as Node).tooltip).forEach((tip, i) => check(tip, `tooltip[${i}]`))
  seriesOf(option as Node).forEach((series, i) => {
    if (isNode(series.tooltip)) check(series.tooltip, `series[${i}].tooltip`)
  })
  return out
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
export function houseViolations(
  option: EChartsOption,
  theme: ChartTheme,
  { legend = "bottom" }: { legend?: LegendPlacement } = {},
): string[] {
  const root = option as Node
  const out: string[] = []
  fontViolations(root, out)
  graphicViolations(root, theme, out)
  barViolations(root, theme, out)
  markViolations(root, theme, out)
  legendViolations(root, out, legend)
  missingLegendViolations(root, out, legend)
  axisViolations(root, out)
  tooltipViolations(root, theme, out)
  categoryViolations(root, out)
  zoomViolations(root, theme, out)
  out.push(...formatterViolations(option), ...tooltipFormatterViolations(option))
  return out
}

/** Every map name the option uses must be the compiled basemap or a registered map. */
export function basemapViolations(compiled: Compiled): string[] {
  const root = compiled.option as Node
  const known = new Set([compiled.basemap, ...(compiled.maps ?? []).map((m) => m.key)])
  const out: string[] = []
  const check = (nodes: Node[], path: string): void =>
    nodes.forEach((node, i) => {
      if (typeof node.map === "string" && !known.has(node.map))
        out.push(`${path}[${i}].map: "${node.map}" is a basemap outside the compiled result`)
    })
  check(list(root.geo), "geo")
  check(list(root.series), "series")
  return out
}
