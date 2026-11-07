/** Cost treemaps: groups with their members inside, sized by value; revenues (negative values) get a panel of their own below. */
import type { TitleComponentOption, TreemapSeriesOption } from "echarts"
import { inkOn } from "@/lib/registry/colour"
import type { ChartStyle } from "../style"
import { clampHeight, GRID_LEFT, GRID_RIGHT } from "./axes"
import { applyTheme, groundStyle, titleStyle } from "./theme"
import { escapeHtml, formatValue, itemTooltip, numberAt } from "./tooltip"
import type { Compiled, CompileOptions, PayloadOf } from "./types"

type TreeNode = PayloadOf<"tree">["data"]["root"]
type TreemapSeriesNodeItemOption = NonNullable<TreemapSeriesOption["data"]>[number]

const BASE_HEIGHT = 340
const PER_LEAF = 3
const REVENUES_HEIGHT = 200
const TITLE_PX = 28
const GAP_PX = 16
/** Kept clear below the last panel so its bottom cells are not cut by the canvas. */
const EDGE_PX = 12
/** Vertical inset of a panel title above its treemap. */
const TITLE_INSET = 8
const LABEL_DARK = "#0b0b0b"
const LABEL_LIGHT = "#ffffff"

interface Leaf {
  group: TreeNode
  node: TreeNode
  value: number
}

/** A leaf with a drawable, non-zero value under each group. */
function leaves(root: TreeNode): Leaf[] {
  const out: Leaf[] = []
  for (const group of root.children ?? []) {
    for (const node of group.children ?? []) {
      const value = node.value
      if (typeof value === "number" && Number.isFinite(value) && value !== 0)
        out.push({ group, node, value })
    }
  }
  return out
}

/** One panel: the groups of `leaves` with their members as cells of `|value|`, coloured by dimension, leaf ink on its fill. */
function panel(
  name: string,
  items: Leaf[],
  style: ChartStyle,
  nameOf: (name: string) => string,
  top: number,
  height: number,
): TreemapSeriesOption {
  const groups = new Map<string, TreemapSeriesNodeItemOption>()
  for (const { group, node, value } of items) {
    const color = style.colorFor(node.name, node.dimension)
    const ink = inkOn(color, LABEL_DARK, LABEL_LIGHT)
    const leaf: TreemapSeriesNodeItemOption = {
      name: node.name,
      value: Math.abs(value),
      itemStyle: { color },
      ...(ink && { label: { color: ink } }),
    }
    const existing = groups.get(group.name)
    if (existing) existing.children?.push(leaf)
    else
      groups.set(group.name, {
        name: group.name,
        itemStyle: { color: style.colorFor(group.name, group.dimension) },
        children: [leaf],
      })
  }
  const ground = groundStyle(style.theme)
  return {
    type: "treemap",
    name,
    data: [...groups.values()],
    top,
    height,
    left: GRID_LEFT,
    right: GRID_RIGHT,
    roam: false,
    nodeClick: false,
    breadcrumb: { show: false },
    itemStyle: ground,
    label: { show: true, formatter: (p) => nameOf(p.name) },
    // A group header is drawn on the page ground, so it keeps the theme ink.
    upperLabel: {
      show: true,
      height: 20,
      color: style.theme.ink,
      formatter: (p) => nameOf(p.name),
    },
    levels: [
      { itemStyle: { gapWidth: 3, borderWidth: 0, ...ground } },
      { itemStyle: { gapWidth: 1, borderWidth: 0, ...ground } },
    ],
  }
}

export function compileCostTreemap(payload: PayloadOf<"tree">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { style } = options
  const all = leaves(data.root)
  if (all.length === 0) throw new Error("every value is zero; nothing to draw")
  const costs = all.filter((leaf) => leaf.value > 0)
  const revenues = all.filter((leaf) => leaf.value < 0)
  const display = new Map<string, string>()
  for (const { group, node } of all) {
    display.set(group.name, style.nameFor(group.name, group.dimension))
    display.set(node.name, style.nameFor(node.name, node.dimension))
  }
  const nameOf = (name: string) => display.get(name) ?? name
  const panels = [
    { title: "System cost", items: costs, wanted: BASE_HEIGHT + PER_LEAF * costs.length },
    { title: "Revenues", items: revenues, wanted: REVENUES_HEIGHT },
  ].filter((entry) => entry.items.length > 0)

  if (panels.length === 1) {
    const [only] = panels
    const height = options.height ?? clampHeight(only.wanted)
    const option = applyTheme(
      {
        tooltip: itemTooltip(
          (p) => `${escapeHtml(nameOf(p.name))} ${formatValue(numberAt(p, 0), unit)}`,
        ),
        series: panel(only.title, only.items, style, nameOf, 0, height - EDGE_PX),
      },
      style.theme,
    )
    return { option, height }
  }

  const wantedTotal = panels.reduce((sum, entry) => sum + entry.wanted, 0)
  const height =
    options.height ?? clampHeight(wantedTotal + panels.length * TITLE_PX + GAP_PX + EDGE_PX)
  const scale = (height - EDGE_PX - GAP_PX - panels.length * TITLE_PX) / wantedTotal
  const titles: TitleComponentOption[] = []
  const series: TreemapSeriesOption[] = []
  let top = 0
  panels.forEach((entry, index) => {
    titles.push({
      id: `panel-${index}`,
      text: entry.title,
      left: GRID_LEFT,
      top: top + TITLE_INSET / 2,
      textStyle: titleStyle(style.theme),
    })
    top += TITLE_PX
    const panelHeight = Math.round(entry.wanted * scale)
    series.push(panel(entry.title, entry.items, style, nameOf, top, panelHeight))
    top += panelHeight + GAP_PX
  })
  const option = applyTheme(
    {
      title: titles,
      tooltip: itemTooltip(
        (p) =>
          `${escapeHtml(`${p.seriesName ?? ""} · ${nameOf(p.name)}`)} ${formatValue(numberAt(p, 0), unit)}`,
      ),
      series,
    },
    style.theme,
  )
  return { option, height }
}
