/**
 * The one ECharts instance every chart in the app mounts through, reports'
 * built statistics today, assistant-authored figure.json options once the
 * chat renders them. Assistant figures can ask for any series or component
 * ECharts ships, so this loads the full build rather than a curated core
 * bundle. The lazy `import("echarts")` keeps that weight out of the initial
 * page and off any route that never draws a chart.
 */
import { useEffect, useRef, useState } from "react"
import type * as EchartsNamespace from "echarts"
import type { ECharts, EChartsOption as FullEChartsOption } from "echarts"
import { useIsDark } from "@/stores/theme"

export type EChartsOption = FullEChartsOption

type EchartsModule = typeof EchartsNamespace

let echartsPromise: Promise<EchartsModule> | null = null

/** Loads the full echarts build and its dark theme once per page. */
function loadEcharts(): Promise<EchartsModule> {
  echartsPromise ??= Promise.all([import("echarts"), import("echarts/theme/dark")]).then(([mod]) => mod)
  return echartsPromise
}

export function EChart({
  option,
  className,
  onInit,
  onOptionSet,
}: {
  option: EChartsOption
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
    void loadEcharts().then((mod) => {
      if (!cancelled) setEcharts(mod)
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
    chart.setOption({ backgroundColor: "transparent", ...option }, true)
    onOptionSetRef.current?.(chart)
  }, [option, isDark, echarts])

  // Nothing to draw into until the module has loaded and the init effect above has run.
  if (!echarts) return null

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
