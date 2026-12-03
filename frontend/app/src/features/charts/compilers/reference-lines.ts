/** Reference lines on the cartesian table forms, as dashed labelled mark lines. */
import { mix } from "@/lib/registry/colour"
import type { ChartTheme } from "@/lib/registry/chart-tokens"
import type { ChartPalette } from "../palette"
import { formatQuantity } from "../format"
import { seriesDimension, type Encoding } from "./series"
import { FONT, INK, textStyle } from "./theme"
import type { CartesianSeries, ReferenceLine } from "./types"

/** How far a label's text moves from its line colour toward the ink, for contrast. */
export const LABEL_INK_MIX = 0.55

/** A series' colour, the ink for a secondary-axis line. */
export function seriesColor(
  palette: ChartPalette,
  enc: Encoding,
  name: string,
  seriesDim: string,
): string {
  const spec = enc.series_specs?.[name]
  if (spec?.axis === "secondary") return palette.theme.ink
  const carrier = spec?.carrier
  return carrier ? palette.colorFor(carrier, "carrier") : palette.colorFor(name, seriesDim)
}

/** Whether a line is a plain value line, not a duration mark. */
export function isValueLine(line: ReferenceLine): boolean {
  return line.orientation !== "vertical" && typeof line.value === "number" && !line.share
}

/** A dashed reference line with its label over a surface halo. */
function referenceMark(
  at: { xAxis: number | string } | { yAxis: number | string },
  text: string,
  color: string,
  theme: ChartTheme,
) {
  return {
    ...at,
    lineStyle: { color, width: INK.edge, type: "dashed" as const },
    label: {
      show: true,
      formatter: text,
      position: "insideEndTop" as const,
      ...textStyle(theme, FONT.text, mix(color, theme.ink, LABEL_INK_MIX)),
      textBorderColor: theme.surface,
      textBorderWidth: INK.halo,
    },
  }
}

/** Draws reference lines as mark lines on one panel's series, swapping the mark keys on horizontal bars. */
export function applyReferenceLines(
  series: CartesianSeries[],
  lines: ReferenceLine[],
  unit: string | null | undefined,
  enc: Encoding,
  palette: ChartPalette,
  opts: { horizontalBars?: boolean } = {},
): void {
  if (series.length === 0) return
  const seriesDim = seriesDimension(enc)
  const marks = new Map<CartesianSeries, ReturnType<typeof referenceMark>[]>()
  for (const line of lines) {
    if (line.share || line.value === "mean") continue
    const isVertical = line.orientation === "vertical"
    if (!isVertical && typeof line.value !== "number") continue
    const target = series.find((entry) => entry.name === line.series) ?? series[0]
    const color = line.series
      ? seriesColor(palette, enc, line.series, seriesDim)
      : palette.theme.muted
    const onX = isVertical !== Boolean(opts.horizontalBars)
    const at = onX ? { xAxis: line.value } : { yAxis: line.value }
    const text =
      line.label ??
      (typeof line.value === "number" && !isVertical
        ? formatQuantity(line.value, unit)
        : String(line.value))
    marks.set(target, [...(marks.get(target) ?? []), referenceMark(at, text, color, palette.theme)])
  }
  for (const [entry, data] of marks) {
    const existing = entry.markLine as { data?: unknown[] } | undefined
    entry.markLine = {
      symbol: "none",
      silent: true,
      animation: false,
      ...existing,
      data: [...(existing?.data ?? []), ...data],
    } as CartesianSeries["markLine"]
  }
}
