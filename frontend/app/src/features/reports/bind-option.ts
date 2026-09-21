/**
 * Binds a plot registry option (`PlotRenderResponse.option`) into a concrete
 * ECharts option: the frame (`ChartFrame`) owns the chart's title, not the
 * canvas, so any `title` key the option carries is dropped; every series
 * whose `name` resolves through `colorFor` and carries no colour of its own
 * gets one, through the same `colorSeriesByName` helper `bindFigure`
 * (`@/components/chart`) uses for an assistant-authored figure — one rule,
 * not two copies of it.
 */
import { colorSeriesByName, type EChartsOption } from "@/components/chart"

export function bindPlotOption(
  option: Record<string, unknown>,
  colorFor: (name: string) => string,
): EChartsOption {
  const { title: _title, ...rest } = structuredClone(option)
  colorSeriesByName(rest.series, colorFor)
  return rest as unknown as EChartsOption
}
