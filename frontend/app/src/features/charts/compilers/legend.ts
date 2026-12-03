/**
 * The house legend below the chart, with the rows it wraps into at a width, estimated high so it never overlaps the axis.
 */
import type { LegendComponentOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartPalette } from "../palette"
import { nameLabel } from "./labels"
import { seriesDimension } from "./series"
import { FONT, textStyle } from "./theme"
import type { Encoding, Panel } from "./types"

const FONT_SIZE = FONT.text
const ITEM_WIDTH = 10
const ITEM_HEIGHT = 10
const ITEM_GAP = 12
const PADDING = 5
/** ECharts' fixed gap between a swatch and its label. */
const ICON_TEXT_GAP = 5
/** Advance widths in em by glyph class, set above measured averages so the estimate errs high. */
const GLYPH_EM: [RegExp, number][] = [
  [/[A-Z]/, 0.74],
  [/[0-9]/, 0.58],
  [/[mw]/, 0.84],
  [/[ijl'.,:| ]/, 0.28],
  [/[ftr()-]/, 0.33],
  [/[a-z]/, 0.57],
]
const OTHER_GLYPH_EM = 0.8

/** The px `text` takes in the house face at `fontSize`, estimated glyph by glyph, rounded up. */
function textWidth(text: string, fontSize: number): number {
  let em = 0
  for (const glyph of text) em += GLYPH_EM.find(([of]) => of.test(glyph))?.[1] ?? OTHER_GLYPH_EM
  return Math.ceil(em * fontSize)
}

/** The rows the house legend wraps `labels` into at `width`. */
export function legendRows(labels: string[], width: number): number {
  if (labels.length === 0) return 0
  const usable = Math.max(1, width - 2 * PADDING)
  let rows = 1
  let used = 0
  for (const label of labels) {
    const item = ITEM_WIDTH + ICON_TEXT_GAP + textWidth(label, FONT_SIZE)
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

/** The px width of the widest entry of a legend stacked in one column, padding included. */
export function legendWidth(labels: string[]): number {
  const widest = Math.max(
    0,
    ...labels.map((label) => ITEM_WIDTH + ICON_TEXT_GAP + textWidth(label, FONT_SIZE)),
  )
  return widest + 2 * PADDING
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
      icon: "rect",
      itemWidth: ITEM_WIDTH,
      itemHeight: ITEM_HEIGHT,
      itemGap: ITEM_GAP,
      padding: PADDING,
      bottom: 0,
      left: 0,
      data: names,
      formatter: nameLabel(nameFor),
      itemStyle: { borderColor: theme.ink, borderWidth: 1 },
      textStyle: textStyle(theme),
    },
    height: legendHeight(legendRows(names.map(nameFor), width)),
  }
}

/** The house legend over a panel's series ids, named by the series dimension. */
export function houseLegendFor(
  panel: Panel,
  enc: Encoding,
  palette: ChartPalette,
  width: number,
): LegendBlock {
  return houseLegend(
    panel.legend,
    (name) => palette.nameFor(name, seriesDimension(enc)),
    width,
    palette.theme,
  )
}
