/**
 * Binds an assistant-authored figure.json (option plus data kept beside it,
 * never inline) into a concrete ECharts option. The stored option is the
 * agent's words; this is the one place that turns a dataset id into rows.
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
  [key: string]: unknown
}

/** `option.dataset`/`option.series` accept either one entry or an array of them. */
function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value ? [value as T] : []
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
    dataset.source = [bound.columns, ...bound.rows]
  }

  for (const series of asList<SeriesEntry>(option.series)) {
    if (!series.name) continue
    if (series.itemStyle?.color !== undefined || series.color !== undefined) continue
    const color = colorFor(series.name)
    if (!color) continue
    series.itemStyle = { ...series.itemStyle, color }
  }

  return option as unknown as EChartsOption
}

/**
 * Probes that the chart can actually respond to a hover, the one interaction
 * every figure needs. Returns null on a healthy chart, the error message
 * otherwise — the caller posts that message back to the session as an event.
 */
export function probeTooltip(chart: ECharts): string | null {
  try {
    chart.dispatchAction({ type: "showTip", seriesIndex: 0, dataIndex: 0 })
    return null
  } catch (error) {
    return error instanceof Error ? error.message : String(error)
  }
}
