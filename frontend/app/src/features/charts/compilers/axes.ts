/** Axes, grid margins, tick formatting and nice bounds shared by the cartesian compilers. */
import type { GridComponentOption, XAXisComponentOption, YAXisComponentOption } from "echarts"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { AxisScale } from "../format"
import { house, nameLabel, scaleLabel } from "./labels"
import { categoryAxisChrome, FONT, valueAxisChrome } from "./theme"

/** An axis the compilers place on either side: the shape the x and y option types share. */
export type CartesianAxis = XAXisComponentOption & YAXisComponentOption

/** Past this many categories, or with a label this long, bars go horizontal. */
export const HORIZONTAL_ABOVE = 6
export const LONG_LABEL = 18
export const BAR_MAX_WIDTH = 40
/** `containLabel` reserves room for tick labels, not for an axis title below them. */
const AXIS_NAME_MARGIN = 44
/** A vertical value axis names its unit above the axis, clear of the tick labels. */
export const UNIT_BAND = 36
/** The slot of a chart whose height the data does not set. */
export const DEFAULT_HEIGHT = 360
/** The band under the plots a time zoom slider sits in. */
export const SLIDER_PX = 40
/** The room the bottom plot's time labels take between it and the slider. */
export const TIME_LABELS_PX = 24
/** The gap between stacked plots, for the lower plot's unit name. */
export const PANEL_GAP_PX = 28
export const MIN_HEIGHT = 240
export const MAX_HEIGHT = 960
const LABEL_FONT = FONT.text
/** Estimated glyph width as a share of the font size. */
const GLYPH_EM = 0.55
/** The shared horizontal grid insets, so every form keeps the same margin to the canvas edge. */
export const GRID_LEFT = 8
export const GRID_RIGHT = 24
/** Below this slot width a vertical axis tilts its labels rather than wrapping them. */
const MIN_SLOT = 70
const TILT = 30
const TILT_WIDTH = 110
/** Label width of a full-width category axis; a facet panel gets its share per column. */
const LABEL_PX = 150
const STEPS = [1, 2, 5, 10]
const TARGET_INTERVALS = 5

/** `px` limited to the heights a chart may take. */
export function clampHeight(px: number): number {
  return Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, Math.round(px)))
}

/** Whether crowded or long category labels call for horizontal bars; never on a time axis. */
export function goesHorizontal(labels: string[], time: boolean): boolean {
  return (
    !time && (labels.length > HORIZONTAL_ABOVE || labels.some((label) => label.length > LONG_LABEL))
  )
}

/** The grid, with room for the value axis' unit (below a horizontal one, above a vertical one), an x title, and the legend below. */
export function grid(opts: {
  horizontal: boolean
  xTitle?: boolean
  legendHeight: number
  leftInset?: number
}): GridComponentOption {
  return {
    left: Math.max(GRID_LEFT, opts.leftInset ?? 0),
    right: GRID_RIGHT,
    top: opts.horizontal ? 24 : UNIT_BAND,
    bottom: (opts.horizontal || opts.xTitle ? AXIS_NAME_MARGIN : 8) + opts.legendHeight,
    containLabel: true,
  }
}

/** Breaks a hyphenated word that would not fit `width` after its hyphens, since ECharts wraps only at spaces. */
export function breakAtHyphens(name: string, width: number | undefined, fontSize: number): string {
  if (width === undefined || !name.includes("-")) return name
  const fits = (text: string) => text.length * fontSize * GLYPH_EM <= width
  const breakWord = (word: string) => {
    if (fits(word)) return word
    // Greedy: keep hyphenated parts together while they fit the width.
    const lines: string[] = []
    for (const part of word.split(/(?<=-)/)) {
      const last = lines[lines.length - 1]
      if (last !== undefined && fits(last + part)) lines[lines.length - 1] = last + part
      else lines.push(part)
    }
    return lines.join("\n")
  }
  return name.split(" ").map(breakWord).join(" ")
}

/** A value axis; the unit sits below a horizontal one and above a vertical one, left-aligned at the axis line. */
export function valueAxis(
  scale: AxisScale,
  theme: ChartTheme,
  opts: { horizontal?: boolean } = {},
): CartesianAxis {
  const chrome = valueAxisChrome(theme)
  const base: CartesianAxis = {
    type: "value",
    name: scale.unit,
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    axisLabel: {
      ...chrome.axisLabel,
      hideOverlap: true,
      formatter: scaleLabel(scale),
    },
    nameTextStyle: chrome.nameTextStyle,
  }
  if (opts.horizontal) return { ...base, nameLocation: "middle", nameGap: 26 }
  return {
    ...base,
    nameLocation: "end",
    nameGap: 12,
    nameTextStyle: { ...chrome.nameTextStyle, align: "left" },
  }
}

export interface CategoryLabels {
  /** The display name of a category id. */
  label: (id: string) => string
  horizontal: boolean
  /** Facet columns: a panel's labels get a share of the full-width slot, tilted (vertical) or truncated (horizontal). */
  cols?: number
  /** The px width of the plot the labels share (single panel); a full-width 640 when unknown. */
  plotWidth?: number
}

function slotRoom(categories: string[], plotWidth = 640): number {
  return Math.floor(plotWidth / Math.max(1, categories.length)) - 10
}

/** The extra left room a single-panel vertical category axis needs when it tilts, so the first label's leftward overhang stays on the canvas; 0 when the labels sit flat. */
export function tiltInset(categories: string[], plotWidth?: number): number {
  if (slotRoom(categories, plotWidth) >= MIN_SLOT) return 0
  const firstSlot = (plotWidth ?? 640) / Math.max(1, categories.length)
  const firstWidth = Math.min(TILT_WIDTH, (categories[0]?.length ?? 0) * LABEL_FONT * GLYPH_EM)
  return Math.max(0, Math.ceil(Math.cos((TILT * Math.PI) / 180) * firstWidth - firstSlot / 2))
}

/** A category axis; horizontal lists the first category at the top, vertical gives each label a slot and breaks hyphens. */
export function categoryAxis(
  categories: string[],
  theme: ChartTheme,
  opts: CategoryLabels,
): CartesianAxis {
  const chrome = categoryAxisChrome(theme)
  const cols = opts.cols ?? 1
  const base: CartesianAxis = {
    type: "category",
    data: categories,
    axisTick: { ...chrome.axisTick, alignWithLabel: true },
    axisLine: chrome.axisLine,
    splitLine: chrome.splitLine,
    nameTextStyle: chrome.nameTextStyle,
  }
  const formatter = nameLabel(opts.label)
  if (opts.horizontal) {
    const slot =
      cols > 1 ? { width: Math.floor(LABEL_PX / cols), overflow: "truncate" as const } : {}
    return {
      ...base,
      inverse: true,
      axisLabel: { ...chrome.axisLabel, hideOverlap: true, ...slot, formatter },
    }
  }
  const room = slotRoom(categories, opts.plotWidth)
  // Facet panels tilt only when their slot is too narrow for a flat label.
  if (cols > 1 && (opts.plotWidth === undefined || room < MIN_SLOT)) {
    return {
      ...base,
      axisLabel: {
        ...chrome.axisLabel,
        interval: 0,
        width: Math.floor(LABEL_PX / cols),
        overflow: "truncate",
        rotate: 30,
        formatter,
      },
    }
  }
  if (room < MIN_SLOT) {
    // Too narrow to give each label a slot: tilt them and let ECharts drop any that would still overprint.
    return {
      ...base,
      axisLabel: {
        ...chrome.axisLabel,
        hideOverlap: true,
        rotate: TILT,
        width: TILT_WIDTH,
        overflow: "truncate",
        formatter,
      },
    }
  }
  const slot = Math.min(LABEL_PX, room)
  // Plain text on purpose: a rich-text label would switch off ECharts' width-based word wrapping.
  return {
    ...base,
    axisLabel: {
      ...chrome.axisLabel,
      interval: 0,
      width: slot,
      overflow: "break",
      lineHeight: 14,
      formatter: house((value: string) => breakAtHyphens(opts.label(value), slot, LABEL_FONT)),
    },
  }
}

/** A time axis whose labels say only what the zoom level needs. */
export function timeAxis(theme: ChartTheme): CartesianAxis {
  const chrome = categoryAxisChrome(theme)
  return {
    type: "time",
    axisLine: chrome.axisLine,
    axisTick: chrome.axisTick,
    splitLine: chrome.splitLine,
    nameTextStyle: chrome.nameTextStyle,
    axisLabel: {
      ...chrome.axisLabel,
      hideOverlap: true,
      showMinLabel: false,
      showMaxLabel: false,
      formatter: {
        year: "{yyyy}",
        month: "{MMM}",
        day: "{d} {MMM}",
        hour: "{HH}:{mm}",
        minute: "{HH}:{mm}",
      },
    },
  }
}

export interface Bounds {
  min: number
  max: number
  interval: number
}

const round12 = (value: number) => Number(value.toFixed(12))

/** `axis` widened to a nice range that holds `low`, `high` and every value in `values`; unchanged without values. */
export function widened(
  axis: CartesianAxis,
  low: number,
  high: number,
  values: number[],
): CartesianAxis {
  if (values.length === 0) return axis
  const bounds = niceBounds(Math.min(low, ...values), Math.max(high, ...values))
  return { ...axis, ...bounds }
}

/** `low` and `high` widened outward to a 1-2-5 x 10^k step, and that step. */
export function niceBounds(low: number, high: number): Bounds {
  const span = high - low || Math.abs(high) || 1
  const raw = span / TARGET_INTERVALS
  const magnitude = 10 ** Math.floor(Math.log10(raw))
  const step = STEPS.map((s) => s * magnitude).find((s) => s >= raw * (1 - 1e-9)) ?? 10 * magnitude
  const min = round12(Math.floor(low / step + 1e-9) * step)
  const max = round12(Math.ceil(high / step - 1e-9) * step)
  return min < max
    ? { min, max, interval: step }
    : { min, max: round12(min + step), interval: step }
}
