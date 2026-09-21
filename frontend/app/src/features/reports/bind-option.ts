/**
 * Binds a plot registry option (`PlotRenderResponse.option`) into a concrete
 * ECharts option, the frame (`ChartFrame`) owns the chart's title, not the
 * canvas, so any `title` key the option carries is dropped. Every series
 * whose `name` resolves through `colorFor` and carries no colour of its own
 * gets one, through the same `colorSeriesByName` helper `bindFigure`
 * (`@/components/chart`) uses for an assistant-authored figure, one rule,
 * not two copies of it.
 *
 * A registry plot showing one dimension (e.g. capacity by carrier) comes back
 * as a single UNNAMED bar series with the dimension on the category axis
 * instead (for example
 * `{"series":[{"type":"bar","data":[...]}],"xAxis":{"type":
 * "category","data":["gas","wind"]}}`), so `colorSeriesByName`, which keys
 * off `series.name`, never fires and every bar renders in ECharts' stock
 * blue. `colorBarSeriesByCategory` is the second pass for exactly that
 * shape, an uncoloured, unnamed bar series over a category axis gets each
 * datum coloured by its own category label instead of the series as a whole.
 */
import { colorSeriesByName, type EChartsOption } from "@/components/chart"

/** `xAxis`/`yAxis`/`series` all accept either one entry or an array of them,
 *  same as ECharts' own option shape. */
function asList<T>(value: unknown): T[] {
  if (Array.isArray(value)) return value as T[]
  return value !== undefined && value !== null ? [value as T] : []
}

interface AxisEntry {
  type?: string
  data?: unknown
}

/** The category labels off the first category axis found among `axis`
 *  (`xAxis` for a vertical bar chart, `yAxis` for a horizontal one), the
 *  series' `data` is index-matched against it either way. */
function categoryLabels(axis: unknown): string[] | undefined {
  for (const candidate of asList<AxisEntry>(axis)) {
    if (candidate?.type === "category" && Array.isArray(candidate.data)) {
      return candidate.data.map(String)
    }
  }
  return undefined
}

interface BarSeriesEntry {
  type?: string
  name?: string
  color?: unknown
  itemStyle?: { color?: unknown; [key: string]: unknown }
  data?: unknown[]
  [key: string]: unknown
}

function coloredDatum(datum: unknown, color: string): unknown {
  if (datum && typeof datum === "object") {
    const entry = datum as { itemStyle?: { color?: unknown; [key: string]: unknown } }
    if (entry.itemStyle?.color !== undefined) return datum
    return { ...entry, itemStyle: { ...entry.itemStyle, color } }
  }
  return { value: datum, itemStyle: { color } }
}

function colorBarSeriesByCategory(
  rest: Record<string, unknown>,
  colorFor: (name: string) => string | undefined,
): void {
  const categories = categoryLabels(rest.xAxis) ?? categoryLabels(rest.yAxis)
  if (!categories) return

  for (const series of asList<BarSeriesEntry>(rest.series)) {
    if (series.type !== "bar" || series.name) continue
    const hasOwnColor = series.color !== undefined || series.itemStyle?.color !== undefined
    if (hasOwnColor || !Array.isArray(series.data)) continue
    series.data = series.data.map((datum, index) => {
      const category = categories[index]
      if (category === undefined) return datum
      const color = colorFor(category)
      return color ? coloredDatum(datum, color) : datum
    })
  }
}

/** ECharts' own default grid leaves large margins inside a fixed-height
 *  chart box when an option carries no `grid` at all, ~80px of dead space
 *  between the x-axis and the frame's `Source: ` caption below it. Applied
 *  only when the option is silent on `grid`, one that sets its own (however
 *  minimal) is left untouched. `top` stays tall enough for a `yAxis.name`
 *  label like `MW` sitting above the plot area. */
const DEFAULT_GRID = { top: 28, right: 16, bottom: 28, left: 40, containLabel: true }

export function bindPlotOption(
  option: Record<string, unknown>,
  colorFor: (name: string) => string,
): EChartsOption {
  const { title: _title, ...rest } = structuredClone(option)
  colorSeriesByName(rest.series, colorFor)
  colorBarSeriesByCategory(rest, colorFor)
  if (rest.grid === undefined) rest.grid = DEFAULT_GRID
  return rest as unknown as EChartsOption
}
