/** Cost treemaps: groups with their members inside, sized by value; revenues (negative values) get a panel of their own below. */
import type { TitleComponentOption, TreemapSeriesOption } from "echarts"
import { inkOn, mix } from "@/lib/registry/colour"
import type { ChartPalette } from "../palette"
import { clampHeight, GRID_LEFT } from "./axes"
import { nameAmountLabel } from "./labels"
import { applyTheme, CHART_FONT, FONT, groundStyle, textStyle, titleStyle } from "./theme"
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
/** How far a group is washed toward the surface. */
const GROUP_WASH = 0.8
const LEAF_RADIUS = 3
const GROUP_RADIUS = 5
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
  palette: ChartPalette,
  nameOf: (name: string) => string,
  unit: string | null | undefined,
  top: number,
  height: number,
): TreemapSeriesOption {
  const groups = new Map<string, TreemapSeriesNodeItemOption>()
  for (const { group, node, value } of items) {
    const color = palette.colorFor(node.name, node.dimension)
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
        itemStyle: {
          color: mix(
            palette.colorFor(group.name, group.dimension),
            palette.theme.surface,
            GROUP_WASH,
          ),
        },
        children: [leaf],
      })
  }
  const ground = groundStyle(palette.theme)
  const total = items.reduce((sum, { value }) => sum + Math.abs(value), 0)
  const labelText = nameAmountLabel(nameOf, unit, { total })
  const rich = {
    // Bottom-aligned, so the smaller segments share the name's baseline instead of floating on its centre.
    amount: { fontFamily: CHART_FONT, fontSize: FONT.amount, verticalAlign: "bottom" as const },
    share: {
      fontFamily: CHART_FONT,
      fontSize: FONT.credit,
      verticalAlign: "bottom" as const,
      padding: [0, 0, 0, 4],
    },
  }
  const labelChrome = { ...textStyle(palette.theme), fontWeight: FONT.emphasis, rich }
  return {
    type: "treemap",
    name,
    data: [...groups.values()],
    top,
    height,
    left: GRID_LEFT,
    right: GRID_LEFT,
    roam: false,
    nodeClick: false,
    breadcrumb: { show: false },
    itemStyle: ground,
    label: {
      ...labelChrome,
      show: true,
      position: "insideTopLeft",
      formatter: labelText,
    },
    // A group header is drawn on the page ground, so it keeps the theme ink.
    upperLabel: {
      ...labelChrome,
      show: true,
      height: 20,
      position: "insideLeft",
      color: palette.theme.ink,
      formatter: labelText,
    },
    levels: [
      { itemStyle: { gapWidth: 3, borderWidth: 0, borderRadius: GROUP_RADIUS, ...ground } },
      { itemStyle: { gapWidth: 1, borderWidth: 0, borderRadius: GROUP_RADIUS, ...ground } },
      { itemStyle: { gapWidth: 0, borderWidth: 0, borderRadius: LEAF_RADIUS } },
    ],
  }
}

export function compileCostTreemap(payload: PayloadOf<"tree">, options: CompileOptions): Compiled {
  const { data, unit } = payload
  const { palette } = options
  const all = leaves(data.root)
  if (all.length === 0) throw new Error("every value is zero; nothing to draw")
  const costs = all.filter((leaf) => leaf.value > 0)
  const revenues = all.filter((leaf) => leaf.value < 0)
  const display = new Map<string, string>()
  for (const { group, node } of all) {
    display.set(group.name, palette.nameFor(group.name, group.dimension))
    display.set(node.name, palette.nameFor(node.name, node.dimension))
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
          palette.theme,
        ),
        series: panel(
          only.title,
          only.items,
          palette,
          nameOf,
          unit,
          TITLE_INSET,
          height - EDGE_PX - TITLE_INSET,
        ),
      },
      palette.theme,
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
      top: top + TITLE_INSET,
      textStyle: titleStyle(palette.theme),
    })
    top += TITLE_PX
    const panelHeight = Math.round(entry.wanted * scale)
    series.push(panel(entry.title, entry.items, palette, nameOf, unit, top, panelHeight))
    top += panelHeight + GAP_PX
  })
  const option = applyTheme(
    {
      title: titles,
      tooltip: itemTooltip(
        (p) =>
          `${escapeHtml(`${p.seriesName ?? ""} · ${nameOf(p.name)}`)} ${formatValue(numberAt(p, 0), unit)}`,
        palette.theme,
      ),
      series,
    },
    palette.theme,
  )
  return { option, height }
}
