/** The conversion graph: bus carriers as hubs, components drawn between them, the backend's layout fitted to the canvas. */
import type { GraphSeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { nodeDisplayName } from "./sankey"
import { mix } from "@/lib/registry/colour"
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

/** `values` mapped onto `offset`..`offset + extent`, snapped to a tenth. */
function fit(values: number[], extent: number, offset: number): number[] {
  const low = Math.min(...values)
  const span = Math.max(...values) - low || 1
  return values.map((value) => Math.round((offset + ((value - low) * extent) / span) * 10) / 10)
}

/** A bus hub: its hue with a surface ring; any other component: the hue tinted toward the surface with a full-hue border. */
function nodeStyle(node: GraphNode, style: CompileOptions["style"]) {
  const hue = style.colorFor(node.id, node.dimension)
  // The ring is 2px of surface; the soft steel shadow outlines it so it reads on the card.
  if (node.kind === "bus")
    return {
      color: hue,
      borderColor: style.theme.surface,
      borderWidth: 2,
      shadowBlur: 2,
      shadowColor: style.theme.steel,
    }
  return {
    color: mix(hue, style.theme.surface, TINT),
    borderColor: hue,
    borderWidth: INK.mark,
  }
}

export function compileConversionGraph(
  payload: PayloadOf<"graph">,
  options: CompileOptions,
): Compiled {
  const { data } = payload
  const { style, width } = options
  const height = options.height ?? clampHeight(BASE_HEIGHT + PER_NODE * data.nodes.length)
  const xs = fit(
    data.nodes.map((node) => node.x),
    Math.max(1, width - 2 * (INSET + PAD)),
    INSET + PAD,
  )
  const ys = fit(
    data.nodes.map((node) => node.y),
    Math.max(1, height - 2 * (INSET + PAD)),
    INSET + PAD,
  )
  const display = new Map(
    data.nodes.map((node) => [
      node.name,
      nodeDisplayName(node.name, node.id, (id) => style.nameFor(id, node.dimension)),
    ]),
  )
  const nameOf = (name: string) => display.get(name) ?? name
  const series: GraphSeriesOption = {
    type: "graph",
    name: "conversions",
    layout: "none",
    roam: true,
    scaleLimit: { min: 0.6, max: 4 },
    // ECharts fits the nodes to this box, so it is what keeps the outermost symbols and labels on the canvas.
    top: PAD,
    left: PAD,
    right: PAD,
    bottom: PAD,
    data: data.nodes.map((node, i) => {
      const { symbol, size } = SYMBOL[node.kind]
      const flipped = xs[i] > LABEL_FLIP * width
      return {
        name: node.name,
        x: xs[i],
        y: ys[i],
        symbol,
        symbolSize: size,
        itemStyle: nodeStyle(node, style),
        ...((node.kind === "bus" || flipped) && {
          label: {
            ...(node.kind === "bus" && { fontSize: 12, fontWeight: FONT.emphasis }),
            ...(flipped && { position: "left" as const }),
          },
        }),
      }
    }),
    links: data.edges.map((edge) => ({
      source: edge.source,
      target: edge.target,
      lineStyle: { color: style.colorFor(edge.bus_carrier, "bus_carrier") },
    })),
    label: {
      ...textStyle(style.theme),
      show: true,
      position: "right",
      textBorderColor: style.theme.surface,
      textBorderWidth: INK.halo,
      formatter: (p) => nameOf(p.name),
    },
    labelLayout: { hideOverlap: true },
    lineStyle: { curveness: 0.25, opacity: 0.45, width: INK.edge },
    edgeSymbol: ["none", "arrow"],
    edgeSymbolSize: 6,
    emphasis: { focus: "adjacency", lineStyle: { width: 3 } },
  }
  const option = applyTheme(
    { tooltip: itemTooltip((p) => escapeHtml(nameOf(p.name)), style.theme), series },
    style.theme,
  )
  return { option, height }
}
