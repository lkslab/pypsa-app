/** PNG and CSV downloads of a live chart and the table it draws. */
import type { ECharts } from "echarts"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useThemeStore } from "@/lib/theme"

const filename = (title: string) =>
  (title.trim() || "chart")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-|-$/g, "")

// A spreadsheet runs a text cell starting with one of these as a formula (OWASP CSV injection).
const FORMULA_LEAD = /^[=+\-@\t\r]/

const csvField = (value: string | number | null) => {
  let text = value === null ? "" : String(value)
  if (typeof value === "string" && FORMULA_LEAD.test(value)) text = `'${text}`
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
}

/**
 * RFC 4180: comma-separated, CRLF line ends, fields with a comma, quote or newline quoted.
 * Text starting with =, +, -, @, tab or CR gets a leading apostrophe so spreadsheets show it
 * as text, not a formula; numbers, negative ones included, pass through unchanged.
 */
function toCsv(data: { columns: string[]; rows: (string | number | null)[][] }): string {
  return (
    [data.columns, ...data.rows].map((row) => row.map(csvField).join(",")).join("\r\n") + "\r\n"
  )
}

/** Download a chart's data table as a CSV file named like its PNG. */
export function downloadCsv(
  data: { columns: string[]; rows: (string | number | null)[][] },
  title: string,
) {
  const url = URL.createObjectURL(new Blob([toCsv(data)], { type: "text/csv;charset=utf-8" }))
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.csv`
  link.click()
  URL.revokeObjectURL(url)
}

/** A dark chart draws light ink, so its export sits on the dark surface token rather than white. */
export function downloadEChartPng(chart: ECharts, title: string) {
  const { isDark } = useThemeStore.getState()
  const url = chart.getDataURL({
    pixelRatio: 2,
    backgroundColor: isDark ? chartTheme(true).surface : "#ffffff",
  })
  const link = document.createElement("a")
  link.href = url
  link.download = `${filename(title)}.png`
  link.click()
}
