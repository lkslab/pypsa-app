/** Download a live chart instance as a PNG. */
import type { ECharts } from "echarts"

const filename = (title: string) =>
  (title.trim() || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")

/**
 * A dark-theme chart draws light text and lines, so exporting it onto the
 * same hardcoded white background made those unreadable. Read the theme off
 * the `dark` class `stores/theme.ts` toggles on `<html>` (the same source
 * every other non-React consumer of the theme uses) rather than threading an
 * `isDark` prop through every caller.
 */
export function downloadEChartPng(chart: ECharts, title: string) {
  const dark = document.documentElement.classList.contains("dark")
  const url = chart.getDataURL({ pixelRatio: 2, backgroundColor: dark ? "#191919" : "#ffffff" })
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.png`
  link.click()
}
