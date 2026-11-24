/**
 * The one ECharts mount every chart goes through: loads the full build lazily and applies the option as given.
 */
import { useEffect, useRef, useState } from "react"
import type { ECharts, EChartsOption as FullEChartsOption } from "echarts"
import { trackHoverRow } from "./hover-row"
import { loadEcharts, type EchartsModule } from "./load-echarts"

export type EChartsOption = FullEChartsOption

export function EChart({
  option,
  className,
  onInit,
  afterRender,
}: {
  option: EChartsOption
  className?: string
  /** The live instance, for callers that need to reach past the option (PNG export). */
  onInit?: (chart: ECharts | null) => void
  /**
   * Runs after each `setOption` and `resize()`, where `dispatchAction` works, unlike `onInit`. Disposes run before the next call and on unmount.
   */
  afterRender?: (chart: ECharts) => () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const [echarts, setEcharts] = useState<EchartsModule | null>(null)
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit
  const afterRenderRef = useRef(afterRender)
  afterRenderRef.current = afterRender
  const disposeHookRef = useRef<(() => void) | null>(null)

  const runAfterRender = (chart: ECharts) => {
    disposeHookRef.current?.()
    disposeHookRef.current = afterRenderRef.current?.(chart) ?? null
  }

  useEffect(() => {
    let cancelled = false
    loadEcharts()
      .then((mod) => {
        if (!cancelled) setEcharts(mod)
      })
      .catch((error: unknown) => {
        if (!cancelled) console.error("Failed to load echarts", error)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    if (!ref.current || !echarts) return
    const chart = echarts.init(ref.current)
    chartRef.current = chart
    onInitRef.current?.(chart)
    const untrackHoverRow = trackHoverRow(chart)
    const observer = new ResizeObserver(() => {
      chart.resize()
      runAfterRender(chart)
    })
    observer.observe(ref.current)
    return () => {
      observer.disconnect()
      untrackHoverRow()
      disposeHookRef.current?.()
      disposeHookRef.current = null
      chart.dispose()
      chartRef.current = null
      onInitRef.current?.(null)
    }
  }, [echarts])

  useEffect(() => {
    // `echarts` is a dependency because the chart is created after the lazy module loads.
    const chart = chartRef.current
    if (!chart) return
    // The screen-reader default sits before the spread so an option's own `aria` wins.
    chart.setOption({ aria: { enabled: true }, ...option }, true)
    runAfterRender(chart)
  }, [option, echarts])

  // Nothing to draw into until the module has loaded and the init effect above has run.
  if (!echarts) return null

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
