/**
 * The series under the pointer, lettered bold in an axis-triggered hover
 * card. The binding's tooltip formatter reads it when it draws a card; the
 * chart's mouse events set it and bold the card already shown, which ECharts
 * does not redraw while the pointer stays on one axis value.
 */
import type { ECharts } from "echarts"

/** The attribute a hover card's row carries: the index of its series. */
export const SERIES_ROW = "data-series"

export interface HoverState {
  series?: number
}

const states = new WeakMap<object, HoverState>()

/** The hover state of one bound option, shared by its formatter and its chart. */
export function hoverStateFor(option: object): HoverState {
  let state = states.get(option)
  if (!state) {
    state = {}
    states.set(option, state)
  }
  return state
}

/** Bold the row of `series` in every hover card under `root`, the others plain. */
export function boldRow(root: ParentNode, series: number | undefined): void {
  for (const row of root.querySelectorAll<HTMLElement>(`[${SERIES_ROW}]`)) {
    row.style.fontWeight = series !== undefined && row.getAttribute(SERIES_ROW) === String(series) ? "600" : ""
  }
}

interface SeriesEvent {
  componentType?: string
  seriesIndex?: number
}

/** Follow the pointer over `chart`'s series into `state`; returns the unsubscribe. */
export function trackHoveredSeries(chart: Pick<ECharts, "on" | "off" | "getDom">, state: HoverState): () => void {
  const set = (series: number | undefined) => {
    if (state.series === series) return
    state.series = series
    boldRow(chart.getDom(), series)
  }
  const over = (event: SeriesEvent) => {
    if (event.componentType === "series") set(event.seriesIndex)
  }
  const out = (event: SeriesEvent) => {
    if (event.componentType === "series") set(undefined)
  }
  const leave = () => set(undefined)
  chart.on("mouseover", over)
  chart.on("mouseout", out)
  chart.on("globalout", leave)
  return () => {
    chart.off("mouseover", over)
    chart.off("mouseout", out)
    chart.off("globalout", leave)
  }
}
