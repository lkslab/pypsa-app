/**
 * Binds an assistant-authored figure.json (option plus data kept beside it,
 * never inline) into a concrete ECharts option. The stored option is the
 * agent's words. This is the one place that turns a dataset id into rows.
 */
import type { ECharts, EChartsOption } from "echarts"

export interface FigureSpec {
  version: 1
  option: Record<string, unknown>
  datasets: Record<string, { columns: string[]; rows: unknown[][] }>
}

interface DatasetEntry {
  id?: string
  source?: unknown
  [key: string]: unknown
}

interface SeriesEntry {
  name?: string
  color?: unknown
  itemStyle?: { color?: unknown; [key: string]: unknown }
  lineStyle?: { color?: unknown; [key: string]: unknown }
  areaStyle?: { color?: unknown; [key: string]: unknown }
  [key: string]: unknown
}

/** `option.dataset`/`option.series` accept either one entry or an array of them. */
function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value ? [value as T] : []
}

/**
 * Colours every series in `seriesValue` (a single entry or an array, as
 * ECharts' own `option.series` accepts) whose `name` resolves through
 * `colorFor` and carries no colour of its own. Mutates each series entry in
 * place. Shared by `bindFigure` below and
 * `bindPlotOption` (`@/features/reports/bind-option`), so an assistant
 * figure and a report chart colour their series by exactly the same rule.
 */
export function colorSeriesByName(
  seriesValue: unknown,
  colorFor: (name: string) => string | undefined,
): void {
  for (const series of asList<SeriesEntry>(seriesValue)) {
    if (!series.name) continue
    const hasOwnColor =
      series.color !== undefined ||
      series.itemStyle?.color !== undefined ||
      series.lineStyle?.color !== undefined ||
      series.areaStyle?.color !== undefined
    if (hasOwnColor) continue
    const color = colorFor(series.name)
    if (!color) continue
    series.itemStyle = { ...series.itemStyle, color }
  }
}

/**
 * Deep-copies the option, fills every `dataset[i]` that has an `id` and no
 * `source` from `datasets[id]`, and colours every series whose `name` resolves
 * through `colorFor` and that carries no colour of its own.
 */
export function bindFigure(spec: FigureSpec, colorFor: (name: string) => string | undefined): EChartsOption {
  const option = structuredClone(spec.option)

  for (const dataset of asList<DatasetEntry>(option.dataset)) {
    if (!dataset.id || dataset.source !== undefined) continue
    const bound = spec.datasets[dataset.id]
    if (!bound) throw new Error(`figure references unknown dataset "${dataset.id}"`)
    // Intentionally aliases `bound`'s rows/columns arrays rather than deep-
    // cloning them: `option` itself is a fresh structuredClone above, so
    // sharing the underlying row data with `spec.datasets` is safe (nothing
    // here mutates a row or column in place) and skips copying a dataset
    // that can be the bulk of a figure's payload.
    dataset.source = [bound.columns, ...bound.rows]
  }

  colorSeriesByName(option.series, colorFor)

  return option as unknown as EChartsOption
}

/**
 * Probes that the chart can actually respond to a hover, the one interaction
 * every figure needs. Returns null on a healthy chart, the error message
 * otherwise. The caller posts that message back to the session as an event.
 */
export function probeTooltip(chart: ECharts): string | null {
  try {
    chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: 0 })
    chart.dispatchAction({ type: "hideTip" })
    return null
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}
