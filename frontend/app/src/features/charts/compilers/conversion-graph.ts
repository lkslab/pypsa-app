/** The conversion graph: bus carriers as hubs, components drawn between them, the backend's layout fitted to the canvas. */
import type { GraphSeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { nameLabel } from "./labels"
import { nodeDisplayName } from "./sankey"
import { mix } from "@/lib/registry/colour"
import { DENSE_NODES, GRAPH_SERIES_ID, graphSectorsHook } from "./graph-sectors"
import { applyTheme, FONT, INK, textStyle } from "./theme"
import { escapeHtml, itemTooltip } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

type GraphNode = PayloadOf<"graph">["data"]["nodes"][number]

const SYMBOL: Record<GraphNode["kind"], { symbol: string; size: number }> = {
  bus: { symbol: "circle", size: 22 },
  link: { symbol: "diamond", size: 14 },
  generator: { symbol: "triangle", size: 12 },
  storage: { symbol: "roundRect", size: 12 },
}
const INSET = 8
/** Clear space between the outermost nodes and the plot edge, for symbols and labels. */
const PAD = 40
/** Past this share of the width a label sits left of its node, so it stays on the canvas. */
const LABEL_FLIP = 0.8
/** How far a component's fill is tinted toward the surface. */
const TINT = 0.4
const BASE_HEIGHT = 400
const PER_NODE = 3.2
/** Room above and left of the sectors for a label, one line of text plus a gap. */
const LABEL_ROOM = FONT.text + 4

/** `values` mapped onto `offset`..`offset + extent` by the span of `range`, snapped to a tenth. */
function fit(values: number[], extent: number, offset: number, range: number[] = values) {
  const low = Math.min(...range)
  const span = Math.max(...range) - low || 1
  const place = (value: number) => Math.round((offset + ((value - low) * extent) / span) * 10) / 10
  return { place, scale: extent / span, points: values.map(place) }
}

/** A bus hub: its hue with a surface ring; any other component: the hue tinted toward the surface with a full-hue border. */
function nodeStyle(node: GraphNode, palette: CompileOptions["palette"]) {
  const hue = palette.colorFor(node.id, node.dimension)
  // The ring is 2px of surface; the soft steel shadow outlines it so it reads on the card.
  if (node.kind === "bus")
    return {
      color: hue,
      borderColor: palette.theme.surface,
      borderWidth: 2,
      shadowBlur: 2,
      shadowColor: palette.theme.steel,
    }
  return {
    color: mix(hue, palette.theme.surface, TINT),
    borderColor: hue,
    borderWidth: INK.mark,
  }
}

export function compileConversionGraph(
  payload: PayloadOf<"graph">,
  options: CompileOptions,
): Compiled {
  const { data } = payload
  const { palette, width } = options
  const height = options.height ?? clampHeight(BASE_HEIGHT + PER_NODE * data.nodes.length)
  const { sectors = [] } = data
  const room = sectors.length > 0 ? LABEL_ROOM : 0
  const xRange = [
    ...data.nodes.map((n) => n.x),
    ...sectors.flatMap((c) => [c.cx - c.rx, c.cx + c.rx]),
  ]
  const yRange = [
    ...data.nodes.map((n) => n.y),
    ...sectors.flatMap((c) => [c.cy - c.ry, c.cy + c.ry]),
  ]
  const xFit = fit(
    data.nodes.map((node) => node.x),
    Math.max(1, width - 2 * (INSET + PAD) - room),
    INSET + PAD + room,
    xRange,
  )
  const yFit = fit(
    data.nodes.map((node) => node.y),
    Math.max(1, height - 2 * (INSET + PAD) - room),
    INSET + PAD + room,
    yRange,
  )
  const xs = xFit.points
  const ys = yFit.points
  const dense = data.nodes.length > DENSE_NODES
  // With sectors ECharts' own box fit must be the identity, or the ellipses drift off the nodes.
  const box =
    sectors.length > 0
      ? {
          left: Math.min(...xs),
          top: Math.min(...ys),
          right: width - Math.max(...xs),
          bottom: height - Math.max(...ys),
        }
      : { left: PAD, top: PAD, right: PAD, bottom: PAD }
  const display = new Map(
    data.nodes.map((node) => [
      node.name,
      nodeDisplayName(node.name, node.id, (id) => palette.nameFor(id, node.dimension)),
    ]),
  )
  const nameOf = (name: string) => display.get(name) ?? name
  const series: GraphSeriesOption = {
    type: "graph",
    id: GRAPH_SERIES_ID,
    name: "conversions",
    layout: "none",
    roam: true,
    scaleLimit: { min: 0.6, max: 4 },
    // ECharts fits the nodes to this box, so it is what keeps the outermost symbols and labels on the canvas.
    ...box,
    data: data.nodes.map((node, i) => {
      const { symbol, size } = SYMBOL[node.kind]
      const flipped = xs[i] > LABEL_FLIP * width
      return {
        name: node.name,
        x: xs[i],
        y: ys[i],
        symbol,
        symbolSize: size,
        itemStyle: nodeStyle(node, palette),
        ...((node.kind === "bus" || flipped || dense) && {
          label: {
            ...(node.kind === "bus" && { fontSize: 12, fontWeight: FONT.emphasis }),
            ...(flipped && { position: "left" as const }),
            ...(dense && node.kind !== "bus" && { show: false }),
          },
        }),
      }
    }),
    links: data.edges.map((edge) => ({
      source: edge.source,
      target: edge.target,
      lineStyle: { color: palette.colorFor(edge.bus_carrier, "bus_carrier") },
    })),
    label: {
      ...textStyle(palette.theme),
      show: true,
      position: "right",
      textBorderColor: palette.theme.surface,
      textBorderWidth: INK.halo,
      formatter: nameLabel(nameOf),
    },
    labelLayout: { hideOverlap: true },
    lineStyle: { curveness: 0.25, opacity: 0.45, width: INK.edge },
    edgeSymbol: ["none", "arrow"],
    edgeSymbolSize: 6,
    emphasis: { focus: "adjacency", lineStyle: { width: 3 } },
  }
  const option = applyTheme(
    { tooltip: itemTooltip((p) => escapeHtml(nameOf(p.name)), palette.theme), series },
    palette.theme,
  )
  if (sectors.length === 0 && !dense) return { option, height }
  const afterRender = graphSectorsHook({
    sectors: sectors.map((c) => ({
      name: c.name,
      cx: xFit.place(c.cx),
      cy: yFit.place(c.cy),
      rx: c.rx * xFit.scale,
      ry: c.ry * yFit.scale,
    })),
    theme: palette.theme,
    componentNames: data.nodes.filter((n) => n.kind !== "bus").map((n) => n.name),
    dense,
  })
  return { option, height, afterRender }
}
