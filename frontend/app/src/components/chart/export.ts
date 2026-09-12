/** Download a live chart instance as a PNG. */
import type { ECharts } from "echarts"

const filename = (title: string) =>
  (title.trim() || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")

export function downloadEChartPng(chart: ECharts, title: string) {
  const url = chart.getDataURL({ pixelRatio: 2, backgroundColor: "#ffffff" })
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.png`
  link.click()
}
