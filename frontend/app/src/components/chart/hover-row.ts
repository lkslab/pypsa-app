/** Bolds the axis-tooltip row of the hovered series, re-applied after each `showTip` because the tooltip rebuilds its rows. */
import type { ECharts } from "echarts"

/** The attribute the axis tooltip puts on each row, holding the row's series index. */
export const SERIES_ROW_ATTRIBUTE = "data-series"

const ROW = `[${SERIES_ROW_ATTRIBUTE}]`

interface SeriesEvent {
  seriesIndex?: number
}

function bold(chart: ECharts, series: number | undefined): void {
  for (const row of chart.getDom().querySelectorAll<HTMLElement>(ROW)) {
    const hovered =
      series !== undefined && row.getAttribute(SERIES_ROW_ATTRIBUTE) === String(series)
    row.style.fontWeight = hovered ? "600" : ""
  }
}

/** Follow the pointer over `chart`'s series; returns the unsubscribe. */
export function trackHoverRow(chart: ECharts): () => void {
  let hovered: number | undefined
  const over = (event: SeriesEvent) => {
    hovered = event.seriesIndex
    bold(chart, hovered)
  }
  const clear = () => {
    hovered = undefined
    bold(chart, undefined)
  }
  const refresh = () => bold(chart, hovered)
  chart.on("mouseover", over)
  chart.on("mouseout", clear)
  chart.on("globalout", clear)
  chart.on("showTip", refresh)
  return () => {
    chart.off("mouseover", over)
    chart.off("mouseout", clear)
    chart.off("globalout", clear)
    chart.off("showTip", refresh)
  }
}
