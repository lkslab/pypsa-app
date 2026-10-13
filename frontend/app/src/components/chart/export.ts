/** Download a live chart instance as a PNG. */
import type { ECharts } from "echarts"

const filename = (title: string) =>
  (title.trim() || "chart").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "")

const csvField = (value: string | number | null) => {
  const text = value === null ? "" : String(value)
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
}

/** RFC 4180: comma-separated, CRLF line ends, fields with a comma, quote or newline quoted. */
export function toCsv(data: { columns: string[]; rows: (string | number | null)[][] }): string {
  return [data.columns, ...data.rows].map((row) => row.map(csvField).join(",")).join("\r\n") + "\r\n"
}

/** Download a chart's data table as a CSV file named like its PNG. */
export function downloadCsv(data: { columns: string[]; rows: (string | number | null)[][] }, title: string) {
  const url = URL.createObjectURL(new Blob([toCsv(data)], { type: "text/csv;charset=utf-8" }))
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.csv`
  link.click()
  URL.revokeObjectURL(url)
}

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
