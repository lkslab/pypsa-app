/**
 * Binds a plot registry option (`PlotRenderResponse.option`) into a concrete
 * ECharts option: the frame (`ChartFrame`) owns the chart's title, not the
 * canvas, so any `title` key the option carries is dropped; every series
 * whose `name` resolves through `colorFor` and carries no colour of its own
 * gets one — the same rule `bindFigure` (`@/components/chart`) applies to an
 * assistant-authored figure, kept in step deliberately.
 */
import type { EChartsOption } from "@/components/chart"

interface SeriesEntry {
  name?: string
  color?: unknown
  itemStyle?: { color?: unknown; [key: string]: unknown }
  lineStyle?: { color?: unknown; [key: string]: unknown }
  areaStyle?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

/** `option.series` accepts either one entry or an array of them. */
function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value ? [value as T] : []
}

export function bindPlotOption(
  option: Record<string, unknown>,
  colorFor: (name: string) => string,
): EChartsOption {
  const { title: _title, ...rest } = structuredClone(option)

  for (const series of asList<SeriesEntry>(rest.series)) {
    if (!series.name) continue
    const hasOwnColor =
      series.color !== undefined ||
      series.itemStyle?.color !== undefined ||
      series.lineStyle?.color !== undefined ||
      series.areaStyle?.color !== undefined
    if (hasOwnColor) continue
    series.itemStyle = { ...series.itemStyle, color: colorFor(series.name) }
  }

  return rest as unknown as EChartsOption
}
