/** Sankeys: nodes coloured by their dimension, links by carrier, labelled by display name. */
import type { SankeySeriesOption } from "echarts"
import { clampHeight } from "./axes"
import { formatQuantity } from "../format"
import { nameAmountLabel } from "./labels"
import { SANKEY_SERIES_ID, sankeyReturnsHook } from "./sankey-returns"
import { applyTheme, FONT, INK, textStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

const NODE_GAP = 12
const NODE_WIDTH = 12
const MARGIN = 28
/** Right margin for the last column's labels: a clipped name and its amount. */
const LABEL_ROOM = 200
const BASE_HEIGHT = 300
const PER_NODE = 12
const FREE_NODES = 10

/** Room a return's lane takes under the diagram, its pipe, the gap and a little air. */
const LANE_ROOM = 22

const NAME_CHARS = 28

/** A long name cut with an ellipsis, so the amount after it always shows. */
export const clipName = (name: string): string =>
  name.length > NAME_CHARS ? `${name.slice(0, NAME_CHARS - 1)}…` : name

/** A node's display name: its carrier's, or its own name with the carrier's display name in it (`battery net charge`, `back to AC`). */
export function nodeDisplayName(name: string, id: string, nameFor: (id: string) => string): string {
  if (name === id) return nameFor(id)
  return name.includes(id) ? name.replace(id, nameFor(id)) : name
}

export function compileSankey(payload: PayloadOf<"sankey">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette } = options
  const display = new Map(
    data.nodes.map((node) => [
      node.name,
      nodeDisplayName(node.name, node.id, (id) => palette.nameFor(id, node.dimension)),
    ]),
  )
  const nameOf = (name: string) => display.get(name) ?? name
  const returns = data.returns ?? []
  // A node's value counts the returns too, so a pipe fits in the free band of its face.
  const through = new Map<string, { into: number; out: number }>()
  for (const link of [...data.links, ...returns]) {
    const out = through.get(link.source) ?? { into: 0, out: 0 }
    through.set(link.source, { ...out, out: out.out + link.value })
    const into = through.get(link.target) ?? { into: 0, out: 0 }
    through.set(link.target, { ...into, into: into.into + link.value })
  }
  const series: SankeySeriesOption = {
    type: "sankey",
    id: SANKEY_SERIES_ID,
    left: MARGIN,
    right: LABEL_ROOM,
    top: MARGIN,
    bottom: MARGIN,
    nodeAlign: "justify",
    nodeWidth: NODE_WIDTH,
    nodeGap: NODE_GAP,
    draggable: false,
    data: data.nodes.map((node) => ({
      name: node.name,
      ...(returns.length > 0 && through.has(node.name)
        ? { value: Math.max(through.get(node.name)!.into, through.get(node.name)!.out) }
        : {}),
      itemStyle: {
        color: palette.colorFor(node.id, node.dimension),
        borderColor: palette.theme.ink,
        borderWidth: INK.mark,
        borderRadius: INK.radius,
      },
    })),
    links: data.links.map((link) => ({
      source: link.source,
      target: link.target,
      value: link.value,
      lineStyle: { color: palette.colorFor(link.carrier, "carrier") },
    })),
    lineStyle: { curveness: 0.5, opacity: 0.55 },
    labelLayout: { hideOverlap: true },
    label: {
      ...textStyle(palette.theme),
      textBorderColor: palette.theme.surface,
      textBorderWidth: INK.halo,
      formatter: nameAmountLabel(nameOf, unit, { clip: clipName }),
      rich: { amount: textStyle(palette.theme, FONT.amount, palette.theme.muted) },
    },
    emphasis: {
      focus: "adjacency",
      label: {
        backgroundColor: palette.theme.surface,
        borderColor: palette.theme.ink,
        borderWidth: 1,
        padding: [2, 5],
      },
    },
  }
  const option = applyTheme(
    {
      tooltip: itemTooltip((p) => {
        // ECharts names an edge `source > target`.
        const who =
          p.dataType === "edge" ? p.name.split(" > ").map(nameOf).join(" → ") : nameOf(p.name)
        return `${escapeHtml(who)} ${formatValue(numberAt(p, 0), unit)}`
      }, palette.theme),
      series,
    },
    palette.theme,
  )
  return {
    option,
    height:
      options.height ??
      clampHeight(
        BASE_HEIGHT +
          PER_NODE * Math.max(0, data.nodes.length - FREE_NODES) +
          LANE_ROOM * returns.length,
      ),
    ...(returns.length > 0
      ? {
          afterRender: sankeyReturnsHook(returns, palette, palette.theme, (value) =>
            formatQuantity(value, unit),
          ),
        }
      : {}),
  }
}
