/**
 * Return arcs for a sankey's loops. ECharts lays a sankey out as a DAG, so the
 * compiler cuts each loop at its weakest edge and lists the cut edges in the
 * series' `returns`. Once ECharts has placed the nodes, this draws each return
 * as a pipe of the flow's own width: out of the bottom of the source's right
 * face, down into a lane under the diagram, left, and up into the bottom of
 * the target's left face (the bottom band of a face is the part ECharts leaves
 * free when a node's value counts the return). Each pipe is cased in ink and
 * carries an arrow and its amount mid-lane (the name is on the node it leaves). The lanes take room under the
 * diagram and the U-turns reach past its sides; the diagram is pushed in to
 * make that room and laid out again. Plain module, no React or DOM, so the
 * headless gallery renderer draws the same arcs. The arcs sit outside the
 * series, so ECharts' hover focus (`emphasis.focus: "adjacency"`) never blurs
 * them; the overlay listens to the sankey's hover itself and fades them along:
 * on a node, every arc not leaving or entering it; on a link, all of them.
 */
import type { ECElementEvent, ECharts } from "echarts"
import { parseColor } from "@/lib/registry/colour"

export interface NodeLayout {
  x: number
  y: number
  dx: number
  dy: number
  value: number
}

export interface SeriesBox {
  x: number
  y: number
  width: number
  height: number
}

export interface ReturnLink {
  source: string
  target: string
  value: number
  /** The caption beside the arrow (the amount, set by the binding); none when empty. */
  label?: string
  lineStyle?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

/** What the house style hands the overlay: the ink, the page ground, the label type and the blur. */
export interface ReturnStyle {
  ink: string
  surface: string
  fontFamily: string
  fontSize: number
  /** The opacity an arc fades to when the hover focus blurs it: what ECharts blurs a link to. */
  blur: number
}

/** One piece of an arc, in the shapes ECharts' graphic component draws (it has no free-form path). */
export type ArcSegment =
  | { type: "bezierCurve"; shape: { x1: number; y1: number; cpx1: number; cpy1: number; cpx2: number; cpy2: number; x2: number; y2: number } }
  | { type: "line"; shape: { x1: number; y1: number; x2: number; y2: number } }

export interface ReturnArc {
  /** The nodes the return leaves and enters, by name. */
  source: string
  target: string
  /** The U-turn out of the source, the lane, and the U-turn into the target. */
  segments: ArcSegment[]
  width: number
  /** The pipe's fill: the carrier colour laid over the page ground, so it reads opaque. */
  color: string
  /** Mid-lane, where the arrow and the caption sit; the arrow points along the flow (left). */
  arrow: { x: number; y: number }
  label: string
}

/** Gap between lanes, and between the diagram and the first lane. */
const LANE_GAP = 8
/** The least horizontal reach of a U-turn's control points; a wide pipe turns on its own width. */
const TURN = 28
/** How far a cubic U-turn's crown gets, as a share of its control points' reach (at t = 1/2). */
const CROWN = 0.75
/** The stroke of the page-ground halo behind a caption. */
const CAPTION_HALO = 3
/** How much of the page ground is mixed into a pipe's colour, like a link at the house opacity. */
const TINT = 0.45
const MIN_WIDTH = 2
const CASING = 0.86
const FALLBACK_COLOR = "#9aa9b7"
// the blur is ECharts' own: a blurred link keeps a tenth of its opacity
const DEFAULT_STYLE: ReturnStyle = { ink: "#1f2a36", surface: "#ffffff", fontFamily: "sans-serif", fontSize: 11, blur: 0.1 }

const px = (value: number) => Math.round(value * 100) / 100

/** `color` with `TINT` of `ground` mixed in; an unparseable colour passes through. */
export function tinted(color: string, ground: string): string {
  const rgb = parseColor(color)
  const base = parseColor(ground)
  if (!rgb || !base) return color
  const mixed = rgb.map((v, i) => Math.round(v * (1 - TINT) + base[i] * TINT))
  return `#${mixed.map((v) => v.toString(16).padStart(2, "0")).join("")}`
}

/** The stroke width of a return: the flow at the source node's own scale. */
function arcWidth(node: NodeLayout, value: number): number {
  return node.value > 0 ? Math.max(MIN_WIDTH, (value / node.value) * node.dy) : 0
}

/** The room arcs need around the series box: below it, and past its left and right edges. */
export interface ArcRoom {
  arcs: ReturnArc[]
  depth: number
  reach: { left: number; right: number }
}

/**
 * Arcs for `returns` over placed `nodes` (coordinates relative to the series
 * box, as ECharts keeps them) in canvas pixels, with the depth below the box
 * and the reach past its sides they need. Lanes are stacked in the order
 * given, the widest first by the compiler's sorting, each as deep as its arc
 * is wide; a U-turn's outer edge gets `CROWN` of its reach plus half the pipe
 * and the casing past the face it leaves.
 */
export function returnArcs(
  nodes: Map<string, NodeLayout>,
  box: SeriesBox,
  returns: ReturnLink[],
  style: ReturnStyle = DEFAULT_STYLE,
): ArcRoom {
  const arcs: ReturnArc[] = []
  let laneTop = box.y + box.height + LANE_GAP
  let reachLeft = 0
  let reachRight = 0
  for (const link of returns) {
    const source = nodes.get(link.source)
    const target = nodes.get(link.target)
    if (!source || !target || !(link.value > 0)) continue
    const width = arcWidth(source, link.value)
    if (width === 0) continue
    const sx = box.x + source.x + source.dx
    const sy = box.y + source.y + source.dy - width / 2
    const tx = box.x + target.x
    const ty = box.y + target.y + target.dy - width / 2
    const lane = laneTop + width / 2
    laneTop += width + LANE_GAP
    const reach = Math.max(TURN, width)
    const crown = CROWN * reach + width / 2 + CASING
    reachRight = Math.max(reachRight, sx + crown - (box.x + box.width))
    reachLeft = Math.max(reachLeft, box.x - (tx - crown))
    const segments: ArcSegment[] = [
      {
        type: "bezierCurve",
        shape: { x1: px(sx), y1: px(sy), cpx1: px(sx + reach), cpy1: px(sy), cpx2: px(sx + reach), cpy2: px(lane), x2: px(sx), y2: px(lane) },
      },
      { type: "line", shape: { x1: px(sx), y1: px(lane), x2: px(tx), y2: px(lane) } },
      {
        type: "bezierCurve",
        shape: { x1: px(tx), y1: px(lane), cpx1: px(tx - reach), cpy1: px(lane), cpx2: px(tx - reach), cpy2: px(ty), x2: px(tx), y2: px(ty) },
      },
    ]
    const raw = typeof link.lineStyle?.color === "string" ? link.lineStyle.color : FALLBACK_COLOR
    arcs.push({
      source: link.source,
      target: link.target,
      segments,
      width: px(width),
      color: tinted(raw, style.surface),
      arrow: { x: px((sx + tx) / 2), y: px(lane) },
      label: link.label ?? "",
    })
  }
  return {
    arcs,
    depth: arcs.length ? laneTop - (box.y + box.height) : 0,
    reach: { left: px(Math.max(0, reachLeft)), right: px(Math.max(0, reachRight)) },
  }
}

// What this reads off ECharts' model: internal but stable since 5.0.
interface SankeySeriesModel {
  seriesIndex: number
  subType?: string
  layoutInfo?: SeriesBox
  option: {
    returns?: unknown
    returnStyle?: unknown
    bottom?: unknown
    left?: unknown
    right?: unknown
    /** Canvas y of the panel's floor when several sankeys stack in one chart; the canvas bottom otherwise. */
    panelBottom?: unknown
  }
  getData(): { count(): number; getName(i: number): string; getItemLayout(i: number): NodeLayout | undefined }
}

interface ModelLike {
  getSeriesByIndex(i: number): SankeySeriesModel | undefined
  getSeriesCount(): number
}

const GRAPHIC_ID = "sankey-returns"

function sankeySeries(chart: ECharts): SankeySeriesModel[] {
  const accessor = (chart as unknown as { getModel?: () => ModelLike | undefined }).getModel
  const model = typeof accessor === "function" ? accessor.call(chart) : undefined
  const found: SankeySeriesModel[] = []
  if (!model) return found
  for (let i = 0; i < model.getSeriesCount(); i++) {
    const series = model.getSeriesByIndex(i)
    if (series?.subType === "sankey" && Array.isArray(series.option.returns)) found.push(series)
  }
  return found
}

function placedNodes(series: SankeySeriesModel): Map<string, NodeLayout> {
  const data = series.getData()
  const nodes = new Map<string, NodeLayout>()
  for (let i = 0; i < data.count(); i++) {
    const layout = data.getItemLayout(i)
    if (layout) nodes.set(data.getName(i), layout)
  }
  return nodes
}

function styleOf(series: SankeySeriesModel): ReturnStyle {
  const raw = series.option.returnStyle
  return raw && typeof raw === "object" ? { ...DEFAULT_STYLE, ...(raw as Partial<ReturnStyle>) } : DEFAULT_STYLE
}

function arcsOf(series: SankeySeriesModel): ArcRoom | null {
  const box = series.layoutInfo
  if (!box) return null
  return returnArcs(placedNodes(series), box, series.option.returns as ReturnLink[], styleOf(series))
}

/** What the sankey under the arcs has under the pointer, as its hover events report it. */
export type Hovered = { kind: "node"; name: string } | { kind: "link" } | null

/**
 * The opacity of each arc under `hovered`, as ECharts' adjacency focus would
 * set it were the arc a link: over a node, an arc leaving or entering it stays
 * and the rest fade to `blur`; over a link, every arc fades (the hovered link
 * is never an arc); with nothing hovered, all stay.
 */
export function arcOpacities(arcs: readonly Pick<ReturnArc, "source" | "target">[], hovered: Hovered, blur = DEFAULT_STYLE.blur): number[] {
  return arcs.map((arc) => {
    if (hovered === null) return 1
    if (hovered.kind === "link") return blur
    return arc.source === hovered.name || arc.target === hovered.name ? 1 : blur
  })
}

type Element = Record<string, unknown> & { id: string }

/** The graphic elements of one arc: ink casing, coloured core, arrow and caption, all at `opacity`. */
function elements(arc: ReturnArc, style: ReturnStyle, id: string, opacity: number): Element[] {
  const stroke = (color: string, width: number, suffix: string) =>
    arc.segments.map((segment, j) => ({
      ...segment,
      id: `${id}-${suffix}-${j}`,
      silent: true,
      z: 1,
      style: { fill: "none", stroke: color, lineWidth: width, lineCap: "butt", opacity },
    }))
  const half = Math.max(5, Math.min(arc.width / 2, 7))
  const { x, y } = arc.arrow
  const caption: Element = {
    type: "text",
    id: `${id}-label`,
    silent: true,
    z: 2,
    x: x + half + 6,
    y,
    style: {
      text: arc.label,
      fill: style.ink,
      // a page-ground halo, drawn under the letters, where the caption crosses a link
      stroke: style.surface,
      lineWidth: CAPTION_HALO,
      fontFamily: style.fontFamily,
      fontSize: style.fontSize,
      verticalAlign: "middle",
      opacity,
    },
  }
  return [
    ...stroke(style.ink, arc.width + 2 * CASING, "casing"),
    ...stroke(arc.color, arc.width, "core"),
    {
      type: "polygon",
      id: `${id}-arrow`,
      silent: true,
      z: 2,
      shape: { points: [[x + half, y - half], [x + half, y + half], [x - half, y]] },
      style: { fill: arc.color, stroke: style.ink, lineWidth: CASING, opacity },
    },
    ...(arc.label ? [caption] : []),
  ]
}

/** One sankey's arcs as last drawn: their element ids per arc, and the blur they fade to. */
interface DrawnSeries {
  seriesIndex: number
  arcs: ReturnArc[]
  ids: string[][]
  blur: number
}

/** The overlay's state on one chart: what it drew, and what the sankey's hover reports. */
interface OverlayState {
  drawn: DrawnSeries[]
  hovered: { seriesIndex: number; on: Hovered } | null
}

const states = new WeakMap<ECharts, OverlayState>()

/** The chart's overlay state, binding the hover handlers once on first use. */
function stateOf(chart: ECharts): OverlayState {
  let state = states.get(chart)
  if (state) return state
  state = { drawn: [], hovered: null }
  states.set(chart, state)
  const over = (event: ECElementEvent) => {
    state!.hovered = {
      seriesIndex: event.seriesIndex ?? 0,
      on: event.dataType === "node" ? { kind: "node", name: String(event.name) } : { kind: "link" },
    }
    applyOpacities(chart, state!)
  }
  const out = () => {
    state!.hovered = null
    applyOpacities(chart, state!)
  }
  chart.on("mouseover", { seriesType: "sankey" }, over as (event: unknown) => void)
  chart.on("mouseout", { seriesType: "sankey" }, out)
  return state
}

/** The hover that bears on `seriesIndex`: a focus blurs within its own series only. */
function hoveredIn(state: OverlayState, seriesIndex: number): Hovered {
  return state.hovered && state.hovered.seriesIndex === seriesIndex ? state.hovered.on : null
}

/** Sets the drawn elements' opacity from the arcs as last drawn and the current hover, without a redraw of the option. */
function applyOpacities(chart: ECharts, state: OverlayState): void {
  const wanted = new Map<string, number>()
  for (const series of state.drawn) {
    const opacities = arcOpacities(series.arcs, hoveredIn(state, series.seriesIndex), series.blur)
    series.ids.forEach((ids, i) => ids.forEach((id) => wanted.set(id, opacities[i])))
  }
  if (wanted.size === 0) return
  // the graphic component names each zrender element after its option id
  chart.getZr().storage.traverse((element) => {
    const opacity = wanted.get(String(element.id))
    const target = element as unknown as { style?: { opacity?: number }; setStyle?: (key: "opacity", value: number) => void }
    if (opacity !== undefined && target.setStyle && target.style?.opacity !== opacity) target.setStyle("opacity", opacity)
  })
}

/**
 * Draws the return arcs of every sankey in `chart`, after its option has been
 * set. A no-op for charts without one. Call again after a resize, since the
 * node positions move with the canvas.
 */
export function overlaySankeyReturns(chart: ECharts): void {
  let found = sankeySeries(chart)
  if (found.length === 0) return
  // First pass: push the diagram up and in where the arcs need room under
  // and beside it, then let ECharts lay it out again.
  const height = chart.getHeight()
  const width = chart.getWidth()
  const margin = (value: unknown) => (typeof value === "number" ? value : 0)
  const pushes = found.flatMap((series) => {
    const placed = arcsOf(series)
    const box = series.layoutInfo
    if (!placed || !box) return []
    const push: Record<string, number> = {}
    const floor = typeof series.option.panelBottom === "number" ? series.option.panelBottom : height
    const below = floor - (box.y + box.height)
    if (placed.depth > below) push.bottom = px(margin(series.option.bottom) + placed.depth - below)
    const beside = width - (box.x + box.width)
    if (placed.reach.right > beside) push.right = px(margin(series.option.right) + placed.reach.right - beside)
    if (placed.reach.left > box.x) push.left = px(margin(series.option.left) + placed.reach.left - box.x)
    return Object.keys(push).length ? [{ seriesIndex: series.seriesIndex, ...push }] : []
  })
  if (pushes.length) {
    chart.setOption({ series: pushes } as Parameters<ECharts["setOption"]>[0])
    found = sankeySeries(chart)
  }
  // Drawn at the opacity the current hover gives them, so a redraw mid-hover (a resize) keeps the fade.
  const state = stateOf(chart)
  state.drawn = []
  const children = found.flatMap((series) => {
    const placed = arcsOf(series)
    if (!placed) return []
    const style = styleOf(series)
    const opacities = arcOpacities(placed.arcs, hoveredIn(state, series.seriesIndex), style.blur)
    const drawn = placed.arcs.map((arc, i) => elements(arc, style, `${GRAPHIC_ID}-${series.seriesIndex}-${i}`, opacities[i]))
    state.drawn.push({ seriesIndex: series.seriesIndex, arcs: placed.arcs, ids: drawn.map((els) => els.map((el) => el.id)), blur: style.blur })
    return drawn.flat()
  })
  chart.setOption({
    graphic: [{ type: "group", id: GRAPHIC_ID, children }],
  } as Parameters<ECharts["setOption"]>[0])
}
