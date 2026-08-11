import { useEffect, useRef } from "react"
import { init, use as registerEcharts, type ComposeOption, type ECharts } from "echarts/core"
import { BarChart, LineChart, type BarSeriesOption, type LineSeriesOption } from "echarts/charts"
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  TooltipComponent,
  type DataZoomComponentOption,
  type GridComponentOption,
  type LegendComponentOption,
  type TooltipComponentOption,
} from "echarts/components"
import { CanvasRenderer } from "echarts/renderers"
import "echarts/theme/dark"
import { useIsDark } from "@/stores/theme"

// Blocks only ever emit bar and line series (area is a line with areaStyle) on
// the components below. Registering them explicitly rather than importing the
// whole distribution keeps the report chunk to what the app actually draws.
registerEcharts([BarChart, LineChart, GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, CanvasRenderer])

export type EChartsOption = ComposeOption<
  | BarSeriesOption
  | LineSeriesOption
  | GridComponentOption
  | TooltipComponentOption
  | LegendComponentOption
  | DataZoomComponentOption
>

export function EChart({
  option,
  className,
  onInit,
}: {
  option: EChartsOption
  className?: string
  /** The live instance, for callers that need to reach past the option (PNG export). */
  onInit?: (chart: ECharts | null) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const isDark = useIsDark()
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit

  useEffect(() => {
    if (!ref.current) return
    const chart = init(ref.current, isDark ? "dark" : undefined)
    chartRef.current = chart
    onInitRef.current?.(chart)
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      chart.dispose()
      chartRef.current = null
      onInitRef.current?.(null)
    }
  }, [isDark])

  useEffect(() => {
    chartRef.current?.setOption({ backgroundColor: "transparent", ...option }, true)
  }, [option, isDark])

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
