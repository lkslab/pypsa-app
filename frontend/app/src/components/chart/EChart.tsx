/**
 * The one ECharts instance every chart in the app mounts through.
 *
 * Loads the full build lazily, so no route that never draws a chart pays for it,
 * and runs every option through `layoutOption` right before `setOption`.
 */
import { useEffect, useRef, useState } from "react"
import type { ECharts, EChartsOption as FullEChartsOption } from "echarts"
import { useIsDark } from "@/stores/theme"
import { layoutOption } from "./layout"
import { loadEcharts, type EchartsModule } from "./load-echarts"

export type EChartsOption = FullEChartsOption

export function EChart({
  option,
  className,
  onInit,
  onOptionSet,
  layout = true,
}: {
  option: EChartsOption
  /**
   * Run the option through `layoutOption`'s band layout. A bound stored chart
   * (`bindFigure`) lays out its own bottom legend and passes `false`.
   */
  layout?: boolean
  className?: string
  /** The live instance, for callers that need to reach past the option (PNG export). */
  onInit?: (chart: ECharts | null) => void
  /**
   * Fired after each `setOption` call actually applies, i.e. once the chart's
   * internal model reflects `option`. Before that, ECharts' own actions
   * (`dispatchAction`) silently no-op, so a tooltip probe or anything else
   * that needs a rendered chart belongs here, never in `onInit`.
   */
  onOptionSet?: (chart: ECharts) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const isDark = useIsDark()
  const [echarts, setEcharts] = useState<EchartsModule | null>(null)
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit
  const onOptionSetRef = useRef(onOptionSet)
  onOptionSetRef.current = onOptionSet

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
    const chart = echarts.init(ref.current, isDark ? "dark" : undefined)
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
  }, [echarts, isDark])

  useEffect(() => {
    // `echarts` is a dependency too. The chart is created asynchronously (the
    // module loads after mount), so this must also fire the moment it exists,
    // not just when `option`/`isDark` themselves change afterwards.
    const chart = chartRef.current
    if (!chart) return
    // The screen-reader default sits before the spread so a spec's own `aria` wins.
    chart.setOption(
      { backgroundColor: "transparent", aria: { enabled: true }, ...(layout ? layoutOption(option) : option) },
      true,
    )
    onOptionSetRef.current?.(chart)
  }, [option, isDark, echarts, layout])

  // Nothing to draw into until the module has loaded and the init effect above has run.
  if (!echarts) return null

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
