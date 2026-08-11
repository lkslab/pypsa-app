/** Download one block's chart as a PNG. Each engine already knows how. */
import type { ECharts } from "echarts/core"
import type { PlotlyLib } from "./PlotlyChart"

const filename = (title: string) =>
  (title.trim() || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")

export function downloadEChartPng(chart: ECharts, title: string) {
  const url = chart.getDataURL({ pixelRatio: 2, backgroundColor: "#ffffff" })
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.png`
  link.click()
}

export async function downloadPlotlyPng(element: HTMLElement, title: string) {
  const mod = await import("plotly.js-dist-min")
  const plotly = (mod.default ?? mod) as unknown as PlotlyLib
  await plotly.downloadImage(element, {
    format: "png",
    scale: 2,
    filename: filename(title),
  })
}
