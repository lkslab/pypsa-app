/**
 * The house legend below the chart, with the rows it wraps into at a width, estimated high so it never overlaps the axis.
 */
import type { LegendComponentOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartStyle } from "../style"
import { seriesDimension } from "./series"
import type { Encoding, Panel } from "./types"

const FONT_SIZE = 12
const ITEM_WIDTH = 12
const ITEM_HEIGHT = 12
const ITEM_GAP = 14
const PADDING = 5
/** ECharts' fixed gap between a swatch and its label. */
const ICON_TEXT_GAP = 5
/** Width of one character in em, a sans face's mixed-case average with a little margin. */
const CHAR_EM = 0.55

/** The rows the house legend wraps `labels` into at `width`. */
export function legendRows(labels: string[], width: number): number {
  if (labels.length === 0) return 0
  const usable = Math.max(1, width - 2 * PADDING)
  let rows = 1
  let used = 0
  for (const label of labels) {
    const item = ITEM_WIDTH + ICON_TEXT_GAP + Math.ceil(label.length * CHAR_EM * FONT_SIZE)
    const next = used === 0 ? item : used + ITEM_GAP + item
    if (used > 0 && next > usable) {
      rows += 1
      used = item
    } else {
      used = next
    }
  }
  return rows
}

/** The height in px the house legend takes over `rows` rows, padding included. */
export function legendHeight(rows: number): number {
  if (rows === 0) return 0
  return rows * Math.max(ITEM_HEIGHT, FONT_SIZE) + (rows - 1) * ITEM_GAP + 2 * PADDING
}

export interface LegendBlock {
  /** The legend over the raw ids, showing display names; nothing without names. */
  legend: LegendComponentOption | undefined
  /** The px the chart grows by for it at the given width. */
  height: number
}

export function houseLegend(
  names: string[],
  nameFor: (name: string) => string,
  width: number,
  theme: ChartTheme,
): LegendBlock {
  if (names.length === 0) return { legend: undefined, height: 0 }
  return {
    legend: {
      type: "plain",
      icon: "roundRect",
      itemWidth: ITEM_WIDTH,
      itemHeight: ITEM_HEIGHT,
      itemGap: ITEM_GAP,
      padding: PADDING,
      bottom: 0,
      left: 0,
      data: names,
      formatter: (name: string) => nameFor(name),
      textStyle: { color: theme.ink, fontSize: FONT_SIZE },
    },
    height: legendHeight(legendRows(names.map(nameFor), width)),
  }
}

/** The house legend over a panel's series ids, named by the series dimension. */
export function houseLegendFor(
  panel: Panel,
  enc: Encoding,
  style: ChartStyle,
  width: number,
): LegendBlock {
  return houseLegend(
    panel.legend,
    (name) => style.nameFor(name, seriesDimension(enc)),
    width,
    style.theme,
  )
}
