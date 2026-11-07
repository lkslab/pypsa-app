/** Sankeys: nodes coloured by their dimension, links by carrier, labelled by display name. */
import type { SankeySeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { applyTheme } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const NODE_GAP = 10
const NODE_WIDTH = 14
const MARGIN = 28
const BASE_HEIGHT = 300
const PER_NODE = 12
const FREE_NODES = 10

/** A node's display name: its carrier's, or its own name with the carrier's display name in it (`battery net charge`, `back to AC`). */
export function nodeDisplayName(name: string, id: string, nameFor: (id: string) => string): string {
  if (name === id) return nameFor(id)
  return name.includes(id) ? name.replace(id, nameFor(id)) : name
}

export function compileSankey(payload: PayloadOf<"sankey">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { style } = options
  const display = new Map(
    data.nodes.map((node) => [
      node.name,
      nodeDisplayName(node.name, node.id, (id) => style.nameFor(id, node.dimension)),
    ]),
  )
  const nameOf = (name: string) => display.get(name) ?? name
  const series: SankeySeriesOption = {
    type: "sankey",
    left: MARGIN,
    right: 140,
    top: MARGIN,
    bottom: MARGIN,
    nodeAlign: "justify",
    nodeWidth: NODE_WIDTH,
    nodeGap: NODE_GAP,
    draggable: false,
    data: data.nodes.map((node) => ({
      name: node.name,
      itemStyle: { color: style.colorFor(node.id, node.dimension) },
    })),
    links: data.links.map((link) => ({
      source: link.source,
      target: link.target,
      value: link.value,
      lineStyle: { color: style.colorFor(link.carrier, "carrier") },
    })),
    emphasis: { focus: "adjacency" },
    lineStyle: { curveness: 0.5, opacity: 0.5 },
    label: {
      fontSize: 11,
      overflow: "truncate",
      width: 120,
      color: style.theme.ink,
      formatter: (p) => nameOf(p.name),
    },
  }
  const option = applyTheme(
    {
      tooltip: itemTooltip((p) => {
        // ECharts names an edge `source > target`.
        const who =
          p.dataType === "edge" ? p.name.split(" > ").map(nameOf).join(" → ") : nameOf(p.name)
        return `${escapeHtml(who)} ${formatValue(numberAt(p, 0), unit)}`
      }),
      series,
    },
    style.theme,
  )
  return {
    option,
    height:
      options.height ??
      clampHeight(BASE_HEIGHT + PER_NODE * Math.max(0, data.nodes.length - FREE_NODES)),
  }
}
