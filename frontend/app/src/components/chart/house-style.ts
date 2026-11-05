/**
 * The house look of every chart: the icon style the reports are drawn in
 * (`plotstyle/icon.mplstyle`), expressed as ECharts option keys. IBM Plex Sans,
 * ink outlines on every bar, node and swatch, a bottom spine and a pale grid
 * only, muted tick labels, square legend swatches, titles in medium weight.
 *
 * `applyHouseStyle` runs inside `bindFigure` after the theme colours and,
 * unlike `applyTheme`, it *sets* the chrome: a compiler emits structure and
 * data, the look is decided here, once, for the chat, reports, fullscreen and
 * the headless gallery alike. Values the style does not own (formatters,
 * widths, positions) are kept. Plain module, no React or DOM.
 */
import { mix } from "@/lib/registry/colour"
import type { ChartTheme } from "./figure-spec"
import { isSlider } from "./legend-layout"
import { tinted } from "./sankey-returns"

// Single quotes on purpose: the SSR renderer writes the family into a double-quoted SVG attribute.
export const CHART_FONT = "'IBM Plex Sans', 'Helvetica Neue', Helvetica, Arial, sans-serif"
export const FONT_SIZE = 11
/** The weight titles, group numbers and direct labels carry (Plex Medium). */
export const EMPHASIS = 500

// Stroke weights in px, the icon reference's at its 560 px width.
/** The axis baseline and frames. */
export const OUTLINE = 1.4
/** Outlines of bars, nodes and legend squares. */
export const MARK = 1.15
/** Seams between stacked segments, and grid lines. */
export const SEAM = 0.86
/** The fill of a stacked area band: near opaque, the bands read as one stack. */
export const STACK_FILL = 0.88
const TICK_LENGTH = 3.6
const SWATCH = 10
/** The ground strip under a bar chart's baseline: an ink band with a steel core on top. */
export const GROUND_INK = 6
export const GROUND_STEEL = 3.4

export const SANKEY_NODE_WIDTH = 12
const SANKEY_NODE_GAP = 12
/** Around the name on a sankey node's hover card, [vertical, horizontal] px. */
const SANKEY_CARD_PADDING = [2, 5]
const SANKEY_LINK_OPACITY = 0.55
/**
 * What a sankey link's opacity drops to when ECharts blurs it (a tenth of its
 * rest, its `focus: "adjacency"` default), and so what a return arc drawn solid
 * in a resting link's tint fades to with it.
 */
export const SANKEY_BLUR_OPACITY = 0.1
/** The edge of a bar: the sankey node's weight, a step over the mark. */
export const EDGE = 1.5
/** The corner radius of a sankey node and of a bar: softened, not round. */
export const CORNER_RADIUS = 2
/** The page-ground halo behind a label that sits on links, in px of stroke. */
export const HALO = 2.5
/** The amount under a sankey node's name, or on a bar, a step smaller than the name. */
export const AMOUNT_SIZE = 9.5
/** A map's credit line (its data sources' licences ask it): a step under the amounts. */
export const CREDIT_SIZE = 8.5

// The conversion graph: the page-ground ring around a hub, its arrow heads,
// the edges' translucency, and the fill and stroke of a sector's region.
export const HUB_RING = 2
const GRAPH_ARROW = 6
const GRAPH_EDGE_OPACITY = 0.45
export const SECTOR_FILL = 0.09
export const SECTOR_STROKE = 0.45

/**
 * Advance widths of the house face in em by glyph class, each a step over
 * Plex Sans' and Arial's measured averages, so the estimate errs high: a card
 * sized by it carries a little slack, never clipped text.
 */
const GLYPH_EM: [RegExp, number][] = [
  [/[A-Z]/, 0.74],
  [/[0-9]/, 0.58],
  [/[mw]/, 0.84],
  [/[ijl'.,:| ]/, 0.28],
  [/[ftr()-]/, 0.33],
  [/[a-z]/, 0.57],
]
const OTHER_GLYPH_EM = 0.8

/** The px `text` takes in the house face at `fontSize`, estimated glyph by glyph, high. */
export function textWidth(text: string, fontSize: number): number {
  let em = 0
  for (const glyph of text) em += GLYPH_EM.find(([of]) => of.test(glyph))?.[1] ?? OTHER_GLYPH_EM
  return Math.ceil(em * fontSize)
}

/** What every chart gets before its own option; the option's own keys win. */
export const HOUSE_DEFAULTS = {
  backgroundColor: "transparent",
  textStyle: { fontFamily: CHART_FONT, fontSize: FONT_SIZE },
} as const

type Obj = Record<string, unknown>

function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value ? [value as T] : []
}

/** `box[key]` with `patch` laid over whatever it held. */
function set(box: Obj, key: string, patch: Obj): void {
  const current = box[key]
  box[key] = { ...(current && typeof current === "object" ? (current as Obj) : {}), ...patch }
}

const text = (theme: ChartTheme, patch: Obj = {}): Obj => ({
  fontFamily: CHART_FONT,
  fontSize: FONT_SIZE,
  color: theme.ink,
  ...patch,
})

/**
 * A value (or log) axis carries the grid: pale lines, no spine, no ticks. A
 * category or time axis carries the spine: an ink baseline with short steel
 * ticks and no grid. Tick labels are muted on both; the value axis' unit, set
 * as its name, is muted too.
 */
function styleAxis(axis: Obj, theme: ChartTheme): void {
  const carriesGrid = axis.type === "value" || axis.type === "log"
  set(axis, "axisLabel", { color: theme.muted, fontFamily: CHART_FONT, fontSize: FONT_SIZE })
  set(axis, "nameTextStyle", { color: theme.muted, fontFamily: CHART_FONT, fontSize: FONT_SIZE })
  if (carriesGrid) {
    axis.axisLine = { show: false }
    axis.axisTick = { show: false }
    set(axis, "splitLine", { show: true, lineStyle: { color: theme.pale, width: SEAM, type: "solid" } })
    // a broken axis' gap: the card ground edged in dashes, the bars it cuts
    // showing faintly through (ECharts' dark theme fills it solid grey)
    if (Array.isArray(axis.breaks) && axis.breaks.length) {
      set(axis, "breakArea", {
        itemStyle: { color: theme.surface, borderColor: theme.steel, borderType: "dashed", borderWidth: 1, opacity: 0.6 },
      })
    }
    return
  }
  const tick = (axis.axisTick ?? {}) as Obj
  axis.axisLine = { show: true, lineStyle: { color: theme.ink, width: OUTLINE } }
  axis.axisTick = { ...tick, show: true, length: TICK_LENGTH, lineStyle: { color: theme.steel, width: 1 } }
  set(axis, "splitLine", { show: false })
}

function styleLegend(legend: Obj, theme: ChartTheme): void {
  legend.icon = "rect"
  legend.itemWidth = SWATCH
  legend.itemHeight = SWATCH
  legend.itemGap = 12
  set(legend, "itemStyle", { borderColor: theme.ink, borderWidth: 1 })
  set(legend, "textStyle", text(theme))
}

function styleTitle(title: Obj, theme: ChartTheme): void {
  set(title, "textStyle", text(theme, { fontWeight: EMPHASIS }))
}

function styleTooltip(tooltip: Obj, theme: ChartTheme): void {
  tooltip.backgroundColor = theme.surface
  tooltip.borderColor = theme.steelLight
  tooltip.borderWidth = 1
  tooltip.padding = [6, 9]
  set(tooltip, "textStyle", text(theme))
}

/**
 * A mark line the compiler drew (a mean, a capacity, a threshold): thin, in
 * the series' own colour and the line type the compiler chose, its label
 * small and muted at the inside end over a page-ground halo so it reads on
 * the curve it crosses. The binding sets the label's text.
 */
function styleMarkLine(series: Obj, theme: ChartTheme): void {
  const marks = series.markLine
  if (!marks || typeof marks !== "object") return
  const box = marks as Obj
  box.symbol = "none"
  box.silent = true
  box.animation = false
  set(box, "lineStyle", { width: MARK })
  set(box, "label", {
    ...text(theme, { fontSize: AMOUNT_SIZE, color: theme.muted }),
    position: "insideEndTop",
    textBorderColor: theme.surface,
    textBorderWidth: HALO,
  })
}

/**
 * A stacked area band: a near-opaque fill edged by a page-ground seam, as
 * stacked bar segments are. A coloured outline would trace the band below
 * wherever this one is zero. A band that sets its own fill opacity (the
 * dispatch envelope) keeps its look.
 */
function styleStackedArea(series: Obj, theme: ChartTheme): void {
  const area = series.areaStyle as Obj | undefined
  if (!area || area.opacity !== undefined || series.stack === undefined) return
  set(series, "areaStyle", { opacity: STACK_FILL })
  set(series, "lineStyle", { color: theme.surface, width: SEAM })
}

/** How much page ground a treemap group's frame and header take over its sector colour. */
export const GROUP_WASH = 0.8
const TREEMAP_LABEL_PADDING = [5, 7]
const TREEMAP_LEAF_RADIUS = 3
const TREEMAP_GROUP_RADIUS = 5

/**
 * A treemap: rounded cells on the page ground, each group a soft card in a
 * wash of its colour (header band and frame), its name in ink with its share
 * muted beside it. A cell letters its name in medium weight top left and,
 * under it, its amount and share a step smaller (`{amount|…}`, lettered by
 * the binding); the ink was chosen per cell to read on its fill.
 */
function styleTreemap(series: Obj, theme: ChartTheme): void {
  set(
    series,
    "label",
    text(theme, {
      fontWeight: EMPHASIS,
      position: "insideTopLeft",
      padding: TREEMAP_LABEL_PADDING,
      overflow: "truncate",
      lineHeight: 15,
      rich: { amount: { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, fontWeight: 400, lineHeight: 14, opacity: 0.85 } },
    }),
  )
  set(
    series,
    "upperLabel",
    text(theme, {
      fontWeight: EMPHASIS,
      padding: [0, TREEMAP_LABEL_PADDING[1]],
      verticalAlign: "middle",
      lineHeight: 16,
      overflow: "truncate",
      rich: { share: { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted } },
    }),
  )
  const wash = (items: unknown) => {
    for (const item of asList<Obj>(items)) {
      if (!item || typeof item !== "object") continue
      const style = (item.itemStyle ?? {}) as Obj
      if (item.children === undefined) {
        item.itemStyle = { ...style, borderRadius: TREEMAP_LEAF_RADIUS }
        continue
      }
      const color = typeof style.color === "string" ? mix(style.color, theme.surface, GROUP_WASH) : theme.surface
      item.itemStyle = { ...style, color, borderColor: color, borderRadius: TREEMAP_GROUP_RADIUS }
      wash(item.children)
    }
  }
  wash(series.data)
}

/**
 * A slider dataZoom in the house greys: a steel-light track, the selected
 * window a tinted steel fill with the data's shadow in steel, handles on the
 * page ground edged in ink. Every key ECharts' dark theme touches is set, so
 * neither mode leaks the registered theme's blue.
 */
function styleSlider(zoom: Obj, theme: ChartTheme): void {
  zoom.borderColor = theme.steelLight
  zoom.backgroundColor = "transparent"
  zoom.fillerColor = tinted(theme.steel, theme.surface)
  set(zoom, "dataBackground", {
    lineStyle: { color: theme.steel, width: SEAM },
    areaStyle: { color: theme.steelLight, opacity: 0.4 },
  })
  set(zoom, "selectedDataBackground", {
    lineStyle: { color: theme.steel, width: SEAM },
    areaStyle: { color: theme.steel, opacity: 0.4 },
  })
  set(zoom, "handleStyle", { color: theme.surface, borderColor: theme.ink, borderWidth: MARK })
  set(zoom, "moveHandleStyle", { color: theme.steel, opacity: 0.6 })
  set(zoom, "brushStyle", { color: theme.steelLight, opacity: 0.3 })
  set(zoom, "textStyle", text(theme, { color: theme.muted, fontSize: AMOUNT_SIZE }))
  set(zoom, "emphasis", { handleStyle: { borderColor: theme.ink } })
}

/** How a bar series sits in its chart: which way it grows and what it shares its grid with. */
interface BarPlace {
  /** Bars grow along x (the category axis is y). */
  horizontal: boolean
  /** The one unstacked bar series on its grid: its bars carry their value. */
  labelled: boolean
  /** The first bar series on its grid: it draws the ground strip at zero. */
  grounded: boolean
}

const index = (value: unknown): number => (typeof value === "number" ? value : 0)

/**
 * Square bars with an ink outline; segments of a stack take the thinner seam.
 * The grounded series draws the ground strip along the baseline, over the
 * bars' feet; a labelled series prints its value past each bar's end (the
 * binding sets the formatter), a negative bar's past its lower end.
 */
function styleBar(series: Obj, theme: ChartTheme, place: BarPlace): void {
  const stacked = series.stack !== undefined && series.stack !== null
  // a bar is edged and softened like a sankey node; a stack's segments keep the thin seam and square joins
  set(series, "itemStyle", {
    borderColor: theme.ink,
    borderWidth: stacked ? SEAM : EDGE,
    borderRadius: stacked ? 0 : CORNER_RADIUS,
  })
  if (place.grounded) {
    const at = place.horizontal ? "xAxis" : "yAxis"
    const ground = [
      { [at]: 0, lineStyle: { color: theme.ink, width: GROUND_INK } },
      { [at]: 0, lineStyle: { color: theme.steelLight, width: GROUND_STEEL } },
    ]
    const own = series.markLine && typeof series.markLine === "object" ? (series.markLine as Obj) : undefined
    // the strip joins any mark line the compiler drew; there each strip item carries its own look
    series.markLine = own
      ? {
          ...own,
          data: [
            ...ground.map((item) => ({ ...item, label: { show: false }, lineStyle: { ...item.lineStyle, type: "solid" } })),
            ...asList<unknown>(own.data),
          ],
        }
      : { silent: true, symbol: "none", animation: false, label: { show: false }, lineStyle: { type: "solid" }, data: ground }
  }
  if (series.role === "base") {
    // a waterfall's footing: carries the ground strip, draws nothing
    series.itemStyle = { color: "transparent", borderWidth: 0 }
    return
  }
  if (series.role === "step") {
    // a waterfall step stands alone on its footing: edged and softened like a bar
    set(series, "itemStyle", { borderWidth: EDGE, borderRadius: CORNER_RADIUS })
    set(series, "label", { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted })
    return
  }
  if (!place.labelled) return
  const outward = place.horizontal ? "right" : "top"
  const inward = place.horizontal ? "left" : "bottom"
  set(series, "label", { show: true, position: outward, fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted })
  set(series, "labelLayout", { hideOverlap: true })
  series.data = asList<unknown>(series.data).map((item) => {
    const value = item && typeof item === "object" ? (item as Obj).value : item
    if (typeof value !== "number" || value >= 0) return item
    const box = item && typeof item === "object" ? (item as Obj) : { value }
    return { ...box, label: { ...((box.label as Obj | undefined) ?? {}), position: inward } }
  })
}

/**
 * Nodes outlined in ink with softened corners, links translucent in their
 * carrier's colour, labels in ink over a page-ground halo so they read on a
 * link: the name on one row, the amount (`{amount|…}`, lettered by the
 * binding) smaller and muted on the next. On hover the node's whole name on
 * a card: the page ground under it with an ink edge, so it reads over the
 * neighbouring label it lands on; the binding sizes each card to its text,
 * since a state inherits the resting label's width and cannot unset it.
 */
function styleSankey(series: Obj, theme: ChartTheme): void {
  series.nodeWidth = SANKEY_NODE_WIDTH
  series.nodeGap = SANKEY_NODE_GAP
  set(series, "itemStyle", { borderColor: theme.ink, borderWidth: MARK, borderRadius: CORNER_RADIUS })
  set(series, "lineStyle", { opacity: SANKEY_LINK_OPACITY, curveness: 0.5 })
  const halo = { textBorderColor: theme.surface, textBorderWidth: HALO }
  set(
    series,
    "label",
    text(theme, { ...halo, rich: { amount: { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, color: theme.muted, ...halo } } }),
  )
  // a label that would sit on its neighbour's is dropped rather than drawn over it
  set(series, "labelLayout", { hideOverlap: true })
  // ECharts shows a dropped label again on hover; the card makes that legible
  set(series, "emphasis", {
    label: {
      show: true,
      overflow: "none",
      backgroundColor: theme.surface,
      borderColor: theme.ink,
      borderWidth: MARK,
      borderRadius: CORNER_RADIUS,
      padding: SANKEY_CARD_PADDING,
    },
  })
  // what the return-arc overlay (`sankey-returns.ts`) cases, grounds and letters its pipes with
  series.returnStyle = { ink: theme.ink, surface: theme.surface, fontFamily: CHART_FONT, fontSize: FONT_SIZE, blur: SANKEY_BLUR_OPACITY }
}

/**
 * The conversion graph, the sector as its only hue: a hub filled solid with a
 * page-ground ring, a component node a tint of the hue with an ink edge,
 * edges translucent in the hue of the bus they touch. Hub names a step larger
 * and in medium weight, component names muted, both over a page-ground halo.
 * The sector regions themselves are drawn by the client (`graph-sectors.ts`)
 * with the style handed over on the series.
 */
function styleGraph(series: Obj, theme: ChartTheme): void {
  const halo = { textBorderColor: theme.surface, textBorderWidth: HALO }
  set(series, "label", text(theme, { color: theme.muted, ...halo }))
  set(series, "lineStyle", { opacity: GRAPH_EDGE_OPACITY, width: EDGE, curveness: 0.25 })
  series.edgeSymbolSize = GRAPH_ARROW
  set(series, "emphasis", { lineStyle: { width: EDGE * 2 } })
  series.data = asList<unknown>(series.data).map((item) => {
    if (!item || typeof item !== "object") return item
    const node = item as Obj
    if (node.kind === "frame") return node
    const itemStyle = (node.itemStyle as Obj | undefined) ?? {}
    const color = typeof itemStyle.color === "string" ? itemStyle.color : undefined
    if (node.kind === "bus") {
      return {
        ...node,
        itemStyle: { ...itemStyle, borderColor: theme.surface, borderWidth: HUB_RING },
        label: { ...((node.label as Obj | undefined) ?? {}), ...text(theme, { fontSize: FONT_SIZE + 1, fontWeight: EMPHASIS, ...halo }) },
      }
    }
    return {
      ...node,
      itemStyle: {
        ...itemStyle,
        // a component node is its sector's hue lightened, edged in the full hue
        ...(color ? { color: tinted(color, theme.surface) } : {}),
        borderColor: color ?? theme.ink,
        borderWidth: MARK,
      },
    }
  })
  // what the region overlay (`graph-sectors.ts`) fills, strokes and letters the sectors with
  series.sectorStyle = {
    ink: theme.ink,
    surface: theme.surface,
    fontFamily: CHART_FONT,
    fontSize: FONT_SIZE,
    fontWeight: EMPHASIS,
    fillOpacity: SECTOR_FILL,
    strokeOpacity: SECTOR_STROKE,
  }
}

/** The diamond of a comparison's net total, ringed in the page ground. */
export const DIAMOND_RING = 1.5
/** A scenario's dot on a comparison's row, ringed so overlapping dots part. */
export const DOT_RING = 1.5

/**
 * A comparison's marks: the net totals as ink diamonds lettered in medium
 * weight over a halo, each scenario's dot ringed in the page ground, the rule
 * from a row's lowest to its highest dot in the pale steel of the grid, and a
 * zero line in the axis colour, dashed.
 */
function styleCompare(series: Obj, theme: ChartTheme): void {
  if (series.role === "total") {
    // a bare total letters the top of an all-positive stack, its dot unseen
    series.itemStyle =
      series.bare === true
        ? { color: "transparent", borderWidth: 0 }
        : { color: theme.ink, borderColor: theme.surface, borderWidth: DIAMOND_RING }
    set(series, "label", {
      fontFamily: CHART_FONT,
      fontSize: AMOUNT_SIZE,
      fontWeight: EMPHASIS,
      color: theme.ink,
      textBorderColor: theme.surface,
      textBorderWidth: HALO,
    })
  } else if (series.role === "scenario" && series.type === "scatter") {
    set(series, "itemStyle", { borderColor: theme.surface, borderWidth: DOT_RING })
  } else if (series.role === "scenario" && series.type === "line") {
    set(series, "lineStyle", { width: 2 })
  } else if (series.role === "range") {
    const marks = (series.markLine ?? {}) as Obj
    marks.label = { show: false }
    marks.lineStyle = { color: theme.steelLight, width: 3, type: "solid", opacity: 0.9 }
    marks.data = asList<Obj>(marks.data).map((item) =>
      !Array.isArray(item) && item.role === "zero"
        ? { ...item, lineStyle: { color: theme.axis, width: 1, type: "dashed" } }
        : item,
    )
    series.markLine = marks
  } else if (series.role === "scorecard") {
    set(series, "label", { fontFamily: CHART_FONT, fontSize: FONT_SIZE, color: theme.ink })
    set(series, "itemStyle", { borderColor: theme.surface, borderWidth: 2, borderRadius: 3 })
  }
}

/** How much page ground a scorecard's ramp is washed with, so ink reads on every cell. */
export const SCORE_WASH = 0.45

/** A scorecard's ramp: the diverging one washed toward the page ground. */
function styleScoreRamp(map: Obj, theme: ChartTheme): void {
  const soft = theme.diverging.map((color) => mix(color, theme.surface, SCORE_WASH))
  map.inRange = { color: soft }
  map.controller = { inRange: { color: soft } }
}

/** Where each bar series sits, read off the axes it is bound to. */
function placeBars(option: Obj): Map<Obj, BarPlace> {
  const xAxes = asList<Obj>(option.xAxis)
  const yAxes = asList<Obj>(option.yAxis)
  const bars = asList<Obj>(option.series).filter((s) => s.type === "bar")
  const gridOf = (s: Obj) => `${index(s.xAxisIndex)}:${index(s.yAxisIndex)}`
  const count = new Map<string, number>()
  for (const s of bars) count.set(gridOf(s), (count.get(gridOf(s)) ?? 0) + 1)
  const seen = new Set<string>()
  const places = new Map<Obj, BarPlace>()
  for (const s of bars) {
    const grid = gridOf(s)
    const x = xAxes[index(s.xAxisIndex)]
    const y = yAxes[index(s.yAxisIndex)]
    const horizontal = x?.type === "value" && y?.type === "category"
    const stacked = s.stack !== undefined && s.stack !== null
    places.set(s, { horizontal, labelled: count.get(grid) === 1 && !stacked, grounded: !seen.has(grid) })
    seen.add(grid)
  }
  return places
}

/** A map's credit line: small muted type haloed in the card ground, legible over land and sea. */
function styleCredit(item: Obj, theme: ChartTheme): void {
  set(item, "style", {
    fill: theme.muted,
    fontFamily: CHART_FONT,
    fontSize: CREDIT_SIZE,
    fontWeight: 400,
    stroke: theme.surface,
    lineWidth: 2.5,
  })
}

/** A map's size key: hollow rings in the support ink on a box of the card ground, the
 * labels in muted type, so it reads over land and sea and claims no series' hue. */
function styleSizeKey(group: Obj, theme: ChartTheme): void {
  const type = { fontFamily: CHART_FONT, fontSize: AMOUNT_SIZE, fontWeight: 400 }
  for (const child of asList<Obj>(group.children)) {
    if (child.role === "sizeKeyGround") set(child, "style", { fill: theme.surface, opacity: 0.88 })
    else if (child.role === "sizeKeyRing") set(child, "style", { fill: "none", stroke: theme.muted, lineWidth: 1 })
    else if (child.role === "sizeKeyTitle") set(child, "style", { ...type, fill: theme.ink, fontWeight: 500 })
    else if (child.role === "sizeKeyText") set(child, "style", { ...type, fill: theme.muted })
  }
}

/** Sets the house chrome on `option` for `theme`, in place. */
export function applyHouseStyle(option: Obj, theme: ChartTheme): void {
  set(option, "textStyle", text(theme))
  for (const axis of [...asList<Obj>(option.xAxis), ...asList<Obj>(option.yAxis)]) styleAxis(axis, theme)
  for (const legend of asList<Obj>(option.legend)) styleLegend(legend, theme)
  for (const title of asList<Obj>(option.title)) styleTitle(title, theme)
  for (const item of asList<Obj>(option.graphic)) {
    if (item?.role === "credit") styleCredit(item, theme)
    else if (item?.role === "sizeKey") styleSizeKey(item, theme)
  }
  if (option.tooltip && typeof option.tooltip === "object") styleTooltip(option.tooltip as Obj, theme)
  for (const zoom of asList<Obj>(option.dataZoom)) if (isSlider(zoom)) styleSlider(zoom, theme)
  for (const map of asList<Obj>(option.visualMap)) if (map.role === "scorecard") styleScoreRamp(map, theme)
  const places = placeBars(option)
  for (const series of asList<Obj>(option.series)) {
    styleMarkLine(series, theme)
    if (series.type === "bar") styleBar(series, theme, places.get(series) ?? { horizontal: false, labelled: false, grounded: false })
    else if (series.type === "sankey") styleSankey(series, theme)
    else if (series.type === "graph") styleGraph(series, theme)
    else if (series.type === "line") styleStackedArea(series, theme)
    else if (series.type === "treemap") styleTreemap(series, theme)
    if (typeof series.role === "string") styleCompare(series, theme)
  }
  // the ground strip stands in for the category axis' spine
  for (const [series, place] of places) {
    if (!place.grounded) continue
    const axes = place.horizontal ? asList<Obj>(option.yAxis) : asList<Obj>(option.xAxis)
    const axis = axes[index(place.horizontal ? series.yAxisIndex : series.xAxisIndex)]
    if (axis?.type === "category") axis.axisLine = { show: false }
  }
}
